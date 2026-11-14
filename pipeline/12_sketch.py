"""Background pictures of the rest of the city around the map (#6) -> out/tiles/<district>_ui/bg_<style>.<sketch.format>.

OSM around the served map (config sketch.query, one cached Overpass query, prefix "sketch") drawn in the map's own
projection (mosaic px, 09_life Proj; buildings extruded from building:levels), so streets, the river and blocks
continue past the map edge. One PNG per style in config sketch.styles (sketch = pencil on paper, atlas = muted
colour preview, night = dark city with tiny lights), sketch.scale PNG px per mosaic px, edges fade out (alpha).
Placement for the viewer (web/background.js): bg.json {origin, scale, size} in mosaic px.
#6 first frame: also a small lossy copy bg_<style>_lo.webp (sketch.lo: 1/factor size, ~50 KB) that the page shows from
the very first frame (critical path, next to the map preview); the full picture crossfades in after the sharp view.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import sys
import zlib
from pathlib import Path
from typing import Any

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFilter

from common import base_args, load_config, path, resolve_squares

poi = __import__("importlib").import_module("10_poi")
fetch = __import__("importlib").import_module("01_fetch_data")
life = poi.life

MAJOR = {"motorway", "trunk", "primary", "secondary", "motorway_link", "trunk_link", "primary_link", "secondary_link"}
GREEN = {"park", "garden", "grass", "forest", "meadow", "cemetery", "allotments", "recreation_ground", "wood"}


def rgb(h: str) -> tuple[int, int, int]:
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))  # type: ignore[return-value]


def rings(g: Any) -> list[np.ndarray]:
    return [np.asarray(p.exterior.coords) for p in getattr(g, "geoms", [g]) if p.geom_type == "Polygon"]


def lines(g: Any) -> list[np.ndarray]:
    return [np.asarray(l.coords) for l in getattr(g, "geoms", [g]) if l.geom_type == "LineString"]


def height(tags: dict[str, str], sk: dict[str, Any]) -> float:
    for k, f in (("height", 1.0), ("building:levels", sk["level_m"])):
        try:
            return max(3.0, float(tags[k].split()[0].replace(",", ".")) * f)
        except (KeyError, ValueError):
            pass
    return float(sk["default_height_m"])


def render(name: str, C: dict[str, str], els: list[dict[str, Any]], pr: Any, org: np.ndarray, k: float,
           size: tuple[int, int], map_rect: tuple[float, float, float, float], sk: dict[str, Any]) -> Image.Image:
    night = name == "night"
    im = Image.new("RGB", size, rgb(C["bg"]))
    d = ImageDraw.Draw(im)
    P = lambda xy, z=0.0: [tuple(p) for p in np.round((pr.img(xy, z) - org) * k).astype(int)]  # noqa: E731
    lamps: list[tuple[int, int]] = []
    # ground: green, water, streets, rail
    for e in els:
        t = e["tags"]
        if (t.get("leisure") in GREEN or t.get("landuse") in GREEN or t.get("natural") == "wood") and "building" not in t:
            for r in rings(e["geom"]):
                d.polygon(P(r), fill=rgb(C["green"]))
    for e in els:
        t = e["tags"]
        if t.get("natural") == "water" or t.get("waterway") == "riverbank":
            for r in rings(e["geom"]):
                d.polygon(P(r), fill=rgb(C["water"]), outline=rgb(C["water_line"]))
    for major in (False, True):
        for e in els:
            hw = e["tags"].get("highway")
            if not hw or (hw in MAJOR) != major or e["tags"].get("tunnel") == "yes":
                continue
            for ln in lines(e["geom"]):
                d.line(P(ln), fill=rgb(C["street_major" if major else "street"]), width=2 if major else 1)
                if night:   # street lights every lamp_m along the line
                    seg = np.diff(ln, axis=0)
                    L = np.r_[0, np.cumsum(np.hypot(*seg.T))]
                    if L[-1] > 0:
                        s = np.arange(sk["lamp_m"] / 2, L[-1], sk["lamp_m"])
                        pts = np.c_[np.interp(s, L, ln[:, 0]), np.interp(s, L, ln[:, 1])]
                        lamps += P(pts) if len(pts) else []
    for e in els:
        if "railway" in e["tags"]:
            for ln in lines(e["geom"]):
                d.line(P(ln), fill=rgb(C["rail"]), width=1)
    # buildings, back to front (smaller image y = further back)
    mx0, my0, mx1, my1 = map_rect
    blds = []
    for e in els:
        if "building" not in e["tags"]:
            continue
        for r in rings(e["geom"]):
            c = pr.img(r.mean(0)[None])[0]
            blds.append((c[1], r, height(e["tags"], sk), e["tags"]))
    blds.sort(key=lambda b: b[0])
    wins: list[tuple[int, int]] = []
    for _, r, h, t in blds:
        p0, p1 = pr.img(r, 0.0), pr.img(r, h)
        ins = sk["hide_inset_px"]
        if p1[:, 0].min() > mx0 + ins and p0[:, 0].max() < mx1 - ins and p1[:, 1].min() > my0 + ins and p0[:, 1].max() < my1 - ins:
            continue  # hidden under the map (the map edge fades out over the picture, so keep a band under it)
        q0, q1 = np.round((p0 - org) * k), np.round((p1 - org) * k)
        for i in range(len(r) - 1):
            d.polygon([tuple(q0[i]), tuple(q0[i + 1]), tuple(q1[i + 1]), tuple(q1[i])], fill=rgb(C["wall"]), outline=rgb(C["line"]))
        d.polygon([tuple(p) for p in q1], fill=rgb(C["roof"]), outline=rgb(C["line"]))
        if night:   # lit windows on the walls facing the viewer, a few per level
            sa = np.sum(p0[:-1, 0] * p0[1:, 1] - p0[1:, 0] * p0[:-1, 1])
            seed = zlib.crc32(np.round(r[0]).astype(int).tobytes())
            rng = np.random.default_rng(seed)
            for i in range(len(r) - 1):
                dx = p0[i + 1, 0] - p0[i, 0]
                if np.sign(-dx) != np.sign(sa):
                    continue
                n = int(np.hypot(*(r[i + 1] - r[i])) // 4)
                for lv in np.arange(sk["level_m"] * 0.6, h - 1, sk["level_m"]):
                    for j in range(n):
                        if rng.random() < sk["window_share"]:
                            f = (j + 0.5) / n
                            wins += P((r[i] + f * (r[i + 1] - r[i]))[None], lv)
    if night:   # warm dots + a soft glow under them
        glow = Image.new("L", size, 0)
        gd = ImageDraw.Draw(glow)
        for x, y in lamps:
            gd.point((x, y), 255)
        glow = glow.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(3))
        im = Image.composite(Image.new("RGB", size, rgb(C["lamp"])), im, glow.point(lambda v: min(255, int(v * sk["glow"]))))
        d = ImageDraw.Draw(im)
        for x, y in wins:
            d.point((x, y), rgb(C["window"]))
        for x, y in lamps:
            d.rectangle((x, y, x + 1, y + 1), fill=rgb(C["lamp"]))
    return im


def index_picture(src: Path, out_dir: Path, n: str) -> dict[str, Any]:
    """#27 per-view GPU memory (DECISIONS T38): the picture as palette indices (one byte per px, row-major, gzip:
    bg_<n>_idx.bin; the browser unpacks it with DecompressionStream, off the main thread) + the palette (RGBA, straight
    alpha). The viewer uploads the indices as R8 textures (1 byte per px instead of 4) in row strips and looks the colour
    up in the shader: the same px. The pictures are quantized (png_colours <= 256) already.
    -> {"pal": [[r, g, b, a]], "w", "h", "file"}"""
    a = np.asarray(Image.open(src).convert("RGBA"))
    pal, idx = np.unique(a.reshape(-1, 4), axis=0, return_inverse=True)
    if len(pal) > 256:
        raise ValueError(f"{src}: {len(pal)} colours (> 256), cannot index")
    f = f"bg_{n}_idx.bin"
    (out_dir / f).write_bytes(gzip.compress(idx.astype(np.uint8).tobytes(), 9, mtime=0))
    return {"pal": pal.astype(int).tolist(), "w": int(a.shape[1]), "h": int(a.shape[0]), "file": f}


def index_pass(out_dir: Path, names: list[str], ext: str, meta: dict[str, Any]) -> bool:
    """Index pictures for every style (idempotent: only missing / older ones). True = bg.json needs writing."""
    ix = meta.setdefault("idx", {})
    changed = False
    for n in names:
        src = out_dir / f"bg_{n}.{ext}"
        if not src.exists():
            continue
        if n in ix and (out_dir / ix[n]["file"]).exists() and (out_dir / ix[n]["file"]).stat().st_mtime >= src.stat().st_mtime:
            continue
        ix[n] = index_picture(src, out_dir, n)
        print(f"  {out_dir / ix[n]['file']} ({(out_dir / ix[n]['file']).stat().st_size / 1e6:.1f} MB, {len(ix[n]['pal'])} colours)")
        changed = True
    return changed


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--index-only", action="store_true", help="#27: only the index pictures of the existing bg_<style> files (no redraw)")
    args = ap.parse_args()
    if not args.district:
        print("12_sketch needs --district (draws around that map)")
        return 1
    cfg = load_config()
    sk = cfg["sketch"]
    resolve_squares(cfg, args)
    crop = poi.mosaic_crop(cfg, args.district)
    if not crop:
        print(f"need {args.district} mosaics with one common crop (05_stitch.py)")
        return 1
    origin, size = crop
    W, H = size
    mx, my = sk["margin_px"]
    org = np.array([-mx, -my], float)
    k = sk["scale"]
    out_dir = path(cfg, "tiles") / f"{args.district}_ui"
    if args.index_only:
        meta_p = out_dir / "bg.json"
        meta = json.loads(meta_p.read_text("utf-8"))
        if args.force:
            meta.pop("idx", None)
        if index_pass(out_dir, list(sk["styles"]), meta["ext"], meta):
            meta_p.write_text(json.dumps(meta), "utf-8")
        print(f"{meta_p}: index pictures up to date")
        return 0
    pr = life.Proj(cfg, origin)
    corners = pr.world(np.array([[-mx, -my], [W + mx, -my], [W + mx, H + my], [-mx, H + my]], float))
    area = (corners[:, 0].min(), corners[:, 1].min(), corners[:, 0].max(), corners[:, 1].max())
    fcfg = {**cfg, "osm": {**cfg["osm"], "sketch_query": sk["query"]}}
    with requests.Session() as session:
        fetch.fetch_osm(session, fcfg, area, False, "sketch_query", "sketch")
    from osm_ground import find_osm
    src = find_osm(path(cfg, "raw") / "osm", area, "sketch")
    ext, lo = sk["format"], sk["lo"]
    key = hashlib.sha1(json.dumps([sk, origin, size, src.name], sort_keys=True).encode()).hexdigest()[:12]
    meta_p = out_dir / "bg.json"
    names = list(sk["styles"])
    if meta_p.exists() and not args.force and json.loads(meta_p.read_text("utf-8")).get("key") == key \
            and all((out_dir / f"bg_{n}.{ext}").exists() and (out_dir / f"bg_{n}_lo.webp").exists() for n in names) and meta_p.stat().st_mtime > Path(__file__).stat().st_mtime:
        meta = json.loads(meta_p.read_text("utf-8"))
        if index_pass(out_dir, names, ext, meta):   # #27: index pictures only (cheap, no redraw)
            meta_p.write_text(json.dumps(meta), "utf-8")
        print(f"skip {meta_p} (up to date)")
        return 0
    els = poi.load_elements(src, cfg["crs"])
    print(f"{args.district}: {len(els)} OSM elements from {src.name}")
    png_size = (math.ceil((W + 2 * mx) * k), math.ceil((H + 2 * my) * k))
    # alpha: fade out over the last fade_px before the PNG edge
    f = sk["fade_px"] * k
    xs, ys = np.arange(png_size[0]), np.arange(png_size[1])
    dx = np.minimum(xs, png_size[0] - 1 - xs)[None, :]
    dy = np.minimum(ys, png_size[1] - 1 - ys)[:, None]
    a = np.clip(np.minimum(dx, dy) / f, 0, 1)
    alpha = Image.fromarray(np.round(255 * a * a * (3 - 2 * a)).astype(np.uint8))
    out_dir.mkdir(parents=True, exist_ok=True)
    for n in names:
        im = render(n, sk["styles"][n], els, pr, org, k, png_size, (0, 0, W, H), sk).convert("RGBA")
        im.putalpha(alpha)
        q = im.quantize(sk["png_colours"], method=Image.Quantize.FASTOCTREE)   # palette: ~3x smaller
        dst = out_dir / f"bg_{n}.{ext}"
        if ext == "webp":   # lossless (lossy smears the 1 px lines and is bigger): ~15 % smaller than the PNG
            q.convert("RGBA").save(dst, lossless=True, quality=100, method=6)
        else:
            q.save(dst, optimize=True)
        (out_dir / f"bg_{n}.{'png' if ext == 'webp' else 'webp'}").unlink(missing_ok=True)   # old format
        print(f"  {dst} {png_size[0]}x{png_size[1]} ({dst.stat().st_size / 1e6:.1f} MB)")
        # low-res copy for the first frame: box-averaged (thin lines turn into faint grey), lossy (it is shown blurred)
        lo_size = (round(png_size[0] / lo["factor"]), round(png_size[1] / lo["factor"]))
        lo_dst = out_dir / f"bg_{n}_lo.webp"
        q.convert("RGBA").resize(lo_size, Image.Resampling.BOX).save(
            lo_dst, quality=lo["quality"], alpha_quality=lo["alpha_quality"], method=6)
        print(f"  {lo_dst} {lo_size[0]}x{lo_size[1]} ({lo_dst.stat().st_size / 1e3:.0f} KB)")
    meta = {"key": key, "origin": org.tolist(), "scale": k, "size": list(png_size), "ext": ext, "lo_scale": k / lo["factor"]}
    index_pass(out_dir, names, ext, meta)
    meta_p.write_text(json.dumps(meta), "utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
