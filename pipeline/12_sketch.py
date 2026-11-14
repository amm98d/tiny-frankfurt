"""Background pictures of the rest of the city around the map (#6) -> out/tiles/<district>_ui/bg_<style>.<sketch.format>.

OSM around the served map (config sketch.query, one cached Overpass query, prefix "sketch") drawn in the map's own
projection (mosaic px, 09_life Proj; buildings extruded from building:levels), so streets, the river and blocks
continue past the map edge. One PNG per style in config sketch.styles (sketch = pencil on paper, atlas = muted
colour preview, night = dark city with tiny lights), sketch.scale PNG px per mosaic px, edges fade out (alpha).
Placement for the viewer (web/background.js): bg.json {origin, scale, size} in mosaic px.
#24 --city: one picture over all 584 city squares (DECISIONS T34 frame), drawn in strips of block_px rows and written as
palette-index blocks (bg_<style>_b/<bx>_<by>.bin, T38 format) + a whole-city bg_<style>_lo.webp; web/background.js
loads the blocks by view within viewer.render.gpu.background_mb.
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

from common import base_args, district_squares, load_config, path, render_frame, resolve_squares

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


# ---------- #24 city-wide background (DECISIONS T34 frame, T38 index format) -------------------------------------
def free_ram_gb() -> float | None:
    """Available physical memory (GB), Windows only (no psutil in the venv); None elsewhere."""
    if sys.platform != "win32":
        return None
    import ctypes

    class MS(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong), ("avail", ctypes.c_ulonglong),
                    ("tpf", ctypes.c_ulonglong), ("apf", ctypes.c_ulonglong), ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong),
                    ("ext", ctypes.c_ulonglong)]
    m = MS()
    m.len = ctypes.sizeof(MS)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.avail / 1e9


def guard(cc: dict[str, Any], out_dir: Path) -> str | None:
    """Stop reason when RAM or the output disk run low (the PC is shared with renders), else None."""
    import shutil

    r = free_ram_gb()
    if r is not None and r < cc["min_free_ram_gb"]:
        return f"free RAM {r:.1f} GB < {cc['min_free_ram_gb']}"
    d = shutil.disk_usage(out_dir).free / 1e9
    if d < cc["min_free_disk_gb"]:
        return f"free disk {d:.1f} GB < {cc['min_free_disk_gb']} at {out_dir}"
    return None


class CityPrims:
    """Everything the pictures draw, projected once to picture px (float32) and bucketed per strip of block_px rows,
    so a strip only touches its own primitives (the whole city never sits in one image)."""

    def __init__(self, n_strips: int, strip: int, pad: int) -> None:
        self.n, self.S, self.pad = n_strips, strip, pad
        self.ground: dict[str, list[np.ndarray]] = {k: [] for k in ("green", "water", "street", "major", "rail")}
        self.gb: dict[str, list[list[int]]] = {k: [[] for _ in range(n_strips)] for k in self.ground}
        self.blds: list[tuple[float, np.ndarray, np.ndarray, np.ndarray | None]] = []   # sort y, q0, q1, windows
        self.bb: list[list[int]] = []
        self.lamps: list[np.ndarray] = []
        self.lb: list[list[int]] = [[] for _ in range(n_strips)]

    def strips(self, pts: np.ndarray, grow: int = 0) -> range:
        y0, y1 = pts[:, 1].min() - self.pad - grow, pts[:, 1].max() + self.pad + grow
        return range(max(0, int(y0 // self.S)), min(self.n, int(y1 // self.S) + 1))

    def add(self, kind: str, pts: np.ndarray) -> None:
        i = len(self.ground[kind])
        self.ground[kind].append(pts.astype(np.float32))
        for s in self.strips(pts, 2):
            self.gb[kind][s].append(i)

    def add_lamps(self, pts: np.ndarray) -> None:
        i = len(self.lamps)
        self.lamps.append(pts.astype(np.float32))
        for s in self.strips(pts, 12):   # the glow reaches ~10 px
            self.lb[s].append(i)

    def finish(self) -> None:
        self.blds.sort(key=lambda b: b[0])   # back to front, over the whole city (same order in every strip)
        self.bb = [[] for _ in range(self.n)]
        for i, (_, q0, q1, _w) in enumerate(self.blds):
            for s in self.strips(np.vstack([q0, q1]), 2):
                self.bb[s].append(i)


def windows(r: np.ndarray, h: float, p0: np.ndarray, pr: Any, org: np.ndarray, k: float, sk: dict[str, Any]) -> np.ndarray | None:
    """Night: lit window dots on the walls facing the viewer, a few per level (picture px)."""
    sa = np.sum(p0[:-1, 0] * p0[1:, 1] - p0[1:, 0] * p0[:-1, 1])
    rng = np.random.default_rng(zlib.crc32(np.round(r[0]).astype(int).tobytes()))
    lv = np.arange(sk["level_m"] * 0.6, h - 1, sk["level_m"])
    out = []
    for i in range(len(r) - 1):
        if np.sign(-(p0[i + 1, 0] - p0[i, 0])) != np.sign(sa):
            continue
        n = int(np.hypot(*(r[i + 1] - r[i])) // 4)
        if n == 0 or not len(lv):
            continue
        li, j = np.nonzero(rng.random((len(lv), n)) < sk["window_share"])
        if len(li):
            f = ((j + 0.5) / n)[:, None]
            out.append(np.round((pr.img(r[i] + f * (r[i + 1] - r[i]), lv[li]) - org) * k))
    return np.vstack(out).astype(np.float32) if out else None


def city_prims(cfg: dict[str, Any], sk: dict[str, Any], files: list[Path], pr: Any, org: np.ndarray, size: tuple[int, int],
               anchor_wh: tuple[int, int], cc: dict[str, Any]) -> CityPrims:
    k, (PW, PH), S = sk["scale"], size, cc["block_px"]
    cp = CityPrims(math.ceil(PH / S), S, cc["pad_px"])

    def P(xy: np.ndarray) -> np.ndarray:
        return ((pr.img(xy) - org) * k).astype(np.float32)

    def inside(p: np.ndarray) -> bool:
        return bool(p[:, 0].max() >= -4 and p[:, 0].min() <= PW + 4 and p[:, 1].max() >= -4 and p[:, 1].min() <= PH + 4)

    W, H = anchor_wh
    ins = sk["hide_inset_px"]
    seen: set[tuple[str, Any]] = set()
    for f in files:
        els = poi.load_elements(f, cfg["crs"], seen)
        for e in els:
            t = e["tags"]
            if (t.get("leisure") in GREEN or t.get("landuse") in GREEN or t.get("natural") == "wood") and "building" not in t:
                for r in rings(e["geom"]):
                    if inside(p := P(r)):
                        cp.add("green", p)
            if t.get("natural") == "water" or t.get("waterway") == "riverbank":
                for r in rings(e["geom"]):
                    if inside(p := P(r)):
                        cp.add("water", p)
            hw = t.get("highway")
            if hw and t.get("tunnel") != "yes":
                for ln in lines(e["geom"]):
                    if not inside(p := P(ln)):
                        continue
                    cp.add("major" if hw in MAJOR else "street", p)
                    L = np.r_[0, np.cumsum(np.hypot(*np.diff(ln, axis=0).T))]
                    s = np.arange(sk["lamp_m"] / 2, L[-1], sk["lamp_m"]) if L[-1] > 0 else []
                    if len(s):   # night: street lights every lamp_m along the line
                        cp.add_lamps(np.round(P(np.c_[np.interp(s, L, ln[:, 0]), np.interp(s, L, ln[:, 1])])))
            if "railway" in t:
                for ln in lines(e["geom"]):
                    if inside(p := P(ln)):
                        cp.add("rail", p)
            if "building" in t:
                h = height(t, sk)
                for r in rings(e["geom"]):
                    m0, m1 = pr.img(r, 0.0), pr.img(r, h)   # anchor map px
                    if m1[:, 0].min() > ins and m0[:, 0].max() < W - ins and m1[:, 1].min() > ins and m0[:, 1].max() < H - ins:
                        continue   # hidden under the anchor's map (same rule as the district picture)
                    q0, q1 = np.round((m0 - org) * k).astype(np.float32), np.round((m1 - org) * k).astype(np.float32)
                    if inside(np.vstack([q0, q1])):
                        cp.blds.append((float(pr.img(r.mean(0)[None])[0][1]), q0, q1, windows(r, h, m0, pr, org, k, sk)))
        print(f"  {f.name}: {len(els)} elements (buildings so far {len(cp.blds)})")
        del els
    cp.finish()
    return cp


def flat(p: np.ndarray, oy: int) -> list[float]:
    return (p - (0, oy)).ravel().tolist()


def draw_strip(name: str, C: dict[str, str], cp: CityPrims, s: int, width: int, sk: dict[str, Any]) -> Image.Image:
    """Strip s (picture rows s*S .. s*S + S) + pad rows above / below; same drawing as render() (district picture)."""
    night, oy = name == "night", s * cp.S - cp.pad
    size = (width, cp.S + 2 * cp.pad)
    im = Image.new("RGB", size, rgb(C["bg"]))
    d = ImageDraw.Draw(im)
    for i in cp.gb["green"][s]:
        d.polygon(flat(cp.ground["green"][i], oy), fill=rgb(C["green"]))
    for i in cp.gb["water"][s]:
        d.polygon(flat(cp.ground["water"][i], oy), fill=rgb(C["water"]), outline=rgb(C["water_line"]))
    for kind, w in (("street", 1), ("major", 2)):
        for i in cp.gb[kind][s]:
            d.line(flat(cp.ground[kind][i], oy), fill=rgb(C["street_major" if w == 2 else "street"]), width=w)
    for i in cp.gb["rail"][s]:
        d.line(flat(cp.ground["rail"][i], oy), fill=rgb(C["rail"]), width=1)
    wins = []
    for i in cp.bb[s]:
        _, q0, q1, wp = cp.blds[i]
        for j in range(len(q0) - 1):
            d.polygon(flat(np.array([q0[j], q0[j + 1], q1[j + 1], q1[j]]), oy), fill=rgb(C["wall"]), outline=rgb(C["line"]))
        d.polygon(flat(q1, oy), fill=rgb(C["roof"]), outline=rgb(C["line"]))
        if night and wp is not None:
            wins.append(wp)
    if night:   # warm dots + a soft glow under them
        lamps = (np.vstack([cp.lamps[i] for i in cp.lb[s]]) - (0, oy)).astype(int).tolist() if cp.lb[s] else []
        glow = Image.new("L", size, 0)
        gd = ImageDraw.Draw(glow)
        for x, y in lamps:
            gd.point((x, y), 255)
        glow = glow.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(3))
        im = Image.composite(Image.new("RGB", size, rgb(C["lamp"])), im, glow.point(lambda v: min(255, int(v * sk["glow"]))))
        d = ImageDraw.Draw(im)
        if wins:
            for x, y in (np.vstack(wins) - (0, oy)).astype(int).tolist():
                d.point((x, y), rgb(C["window"]))
        for x, y in lamps:
            d.rectangle((x, y, x + 1, y + 1), fill=rgb(C["lamp"]))
    return im


def city_palette(im: Image.Image, n: int) -> tuple[Image.Image, np.ndarray, np.ndarray]:
    """Fixed RGB palette for every strip (from one dense sample strip): P image for quantize, colours (K, 3), and a
    lookup that folds the padding slots onto slot 0."""
    q = im.quantize(n, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)
    used = np.unique(np.asarray(q))
    cols = np.unique(np.array(q.getpalette()[:768], np.uint8).reshape(-1, 3)[used], axis=0)
    pal = Image.new("P", (1, 1))
    pal.putpalette(np.vstack([cols, np.repeat(cols[:1], 256 - len(cols), 0)]).ravel().tolist())
    lut = np.array([i if i < len(cols) else 0 for i in range(256)], np.uint8)
    return pal, cols, lut


def city_main(cfg: dict[str, Any], args: Any) -> int:
    import shutil

    from shapely.geometry import Polygon as SPoly, box as sbox

    from osm_ground import find_osm

    sk = cfg["sketch"]
    cc = sk["city"]
    k, S, A = sk["scale"], cc["block_px"], cc["alpha_levels"]
    crop = poi.mosaic_crop(cfg, args.district)   # anchor: its mosaic px = the viewer's map px (T34)
    if not crop:
        print(f"need {args.district} mosaics with one common crop (05_stitch.py)")
        return 1
    aorg, asize = crop
    squares = sorted({s for d in cc["districts"] for s in district_squares(cfg, d)})
    wins = [render_frame(cfg, s)["px_window"] for s in squares]
    fx0, fy0 = min(w[0] for w in wins), min(w[1] for w in wins)
    fx1, fy1 = max(w[0] + w[2] for w in wins), max(w[1] + w[3] for w in wins)
    mx, my = sk["margin_px"]
    org = np.array([fx0 - aorg[0] - mx, fy0 - aorg[1] - my], float)   # picture origin in anchor map px
    PW, PH = math.ceil((fx1 - fx0 + 2 * mx) * k), math.ceil((fy1 - fy0 + 2 * my) * k)
    print(f"city frame: {len(squares)} squares, global px {fx0},{fy0} .. {fx1},{fy1}; picture {PW} x {PH} px")
    out_dir = path(cfg, "tiles") / cc["out"]
    out_dir.mkdir(parents=True, exist_ok=True)
    if why := guard(cc, out_dir):
        print(f"stop: {why}")
        return 3
    pr = life.Proj(cfg, aorg)
    foot = SPoly(pr.world(org + np.array([[0, 0], [PW, 0], [PW, PH], [0, PH]], float) / k))
    cm = cc["chunk_m"]
    x0, y0, x1, y1 = foot.bounds
    chunks = [(cx, cy, cx + cm, cy + cm) for cx in range(int(x0 // cm * cm), int(x1) + 1, cm)
              for cy in range(int(y0 // cm * cm), int(y1) + 1, cm) if foot.intersects(sbox(cx, cy, cx + cm, cy + cm))]
    ocfg = {**cfg, "paths": {**cfg["paths"], "raw": cc["osm_dir"]}, "osm": {**cfg["osm"], "sketch_query": sk["query"]}}
    osm_dir = path(ocfg, "raw") / "osm"
    files = []
    with requests.Session() as session:
        for i, ch in enumerate(chunks):
            print(f"OSM chunk {i + 1}/{len(chunks)} {ch}")
            try:   # a district picture's cached query (data/raw/osm) may cover the chunk already
                files.append(find_osm(path(cfg, "raw") / "osm", ch, "sketch"))
                print(f"  use {files[-1].name}")
                continue
            except FileNotFoundError:
                pass
            fetch.fetch_osm(session, ocfg, ch, False, "sketch_query", "sketch")
            files.append(find_osm(osm_dir, ch, "sketch"))
    names = list(sk["styles"])
    key = hashlib.sha1(json.dumps([sk, [fx0, fy0, fx1, fy1], aorg, asize, [f.name for f in files]], sort_keys=True).encode()).hexdigest()[:12]
    meta_p = out_dir / "bg.json"
    if meta_p.exists() and not args.force and meta_p.stat().st_mtime > Path(__file__).stat().st_mtime \
            and json.loads(meta_p.read_text("utf-8")).get("key") == key and all((out_dir / f"bg_{n}_lo.webp").exists() for n in names):
        print(f"skip {meta_p} (up to date)")
        return 0
    print("projecting OSM ...")
    cp = city_prims(cfg, sk, files, pr, org, (PW, PH), (asize[0], asize[1]), cc)
    # edge fade (alpha) per row / column: never a full-size array
    f = sk["fade_px"] * k
    ax = np.clip(np.minimum(np.arange(PW), PW - 1 - np.arange(PW)) / f, 0, 1)
    ay = np.clip(np.minimum(np.arange(PH), PH - 1 - np.arange(PH)) / f, 0, 1)
    ny, F, levels = cp.n, cc["lo_factor"], cc["levels"]
    if any(S % f or S % F for f in levels):
        raise ValueError("block_px must be a multiple of every level factor and of lo_factor")
    sample = min(ny - 1, max(0, int((asize[1] / 2 - org[1]) * k // S)))   # palette strip: through the anchor (densest)
    lo_w, lo_h = math.ceil(PW / F), math.ceil(PH / F)
    lo_mb = lo_w * lo_h * 4 / 2 ** 20
    max_blocks = int((cfg["viewer"]["render"]["gpu"]["background_mb"] - lo_mb - 0.01) / (S * S / 2 ** 20))
    meta: dict[str, Any] = {"key": key, "origin": org.tolist(), "scale": k, "size": [PW, PH], "ext": sk["format"],
                            "lo_scale": k / F, "squares": len(squares), "blocks": {}}

    def box_mean(rgba: np.ndarray, f: int, w: int) -> np.ndarray:   # (rows, PW, 4) -> (ceil(rows / f), w, 4)
        hp = math.ceil(len(rgba) / f) * f
        rgba = np.pad(rgba, ((0, hp - len(rgba)), (0, w * f - rgba.shape[1]), (0, 0)), mode="edge")
        return rgba.reshape(hp // f, f, w, f, 4).mean((1, 3))

    def write_blocks(idx: np.ndarray, by: int, d: Path, uni: dict[str, int]) -> int:   # one row of blocks -> bytes
        nb = 0
        for bx in range(math.ceil(idx.shape[1] / S)):
            blk = idx[:, bx * S:(bx + 1) * S]
            if blk.min() == blk.max():   # one colour: no file, the viewer draws it from a 1 x 1 texture
                uni[f"{bx}_{by}"] = int(blk[0, 0])
                continue
            data = gzip.compress(np.ascontiguousarray(blk).tobytes(), 9, mtime=0)
            (d / f"{bx}_{by}.bin").write_bytes(data)
            nb += len(data)
        return nb

    for n in names:
        C = sk["styles"][n]
        pal_img, cols, lut = city_palette(draw_strip(n, C, cp, sample, PW, sk), sk["png_colours"] // A)
        pal = [[int(c[0]), int(c[1]), int(c[2]), round(lv * 255 / (A - 1))] for c in cols for lv in range(A)]
        palarr = np.array(pal, np.float32)
        lv_meta, lv_idx, lv_bytes = [], {}, {}
        for f in levels:
            d = out_dir / f"bg_{n}_b{'' if f == 1 else f}"
            shutil.rmtree(d, ignore_errors=True)
            d.mkdir()
            w, h = math.ceil(PW / f), math.ceil(PH / f)
            lv_meta.append({"f": f, "w": w, "h": h, "nx": math.ceil(w / S), "ny": math.ceil(h / S), "dir": d.name, "u": {}})
            lv_bytes[f] = 0
            if f > 1:   # coarser level: whole picture kept as indices (1/f^2 of it: ~13 MB at f = 4)
                lv_idx[f] = np.zeros((h, w), np.uint8)
        lo = np.zeros((lo_h, lo_w, 4), np.float32)
        for s in range(ny):
            if why := guard(cc, out_dir):
                print(f"stop at {n} strip {s}: {why}")
                return 3
            rows = min(S, PH - s * S)
            q = lut[np.asarray(draw_strip(n, C, cp, s, PW, sk).quantize(palette=pal_img, dither=Image.Dither.NONE))][cp.pad:cp.pad + rows]
            a = np.minimum(ay[s * S:s * S + rows, None], ax[None, :])
            idx = (q.astype(np.uint16) * A + np.rint(a * a * (3 - 2 * a) * (A - 1)).astype(np.uint16)).astype(np.uint8)
            rgba = palarr[idx]
            for L in lv_meta:
                f = L["f"]
                if f == 1:
                    lv_bytes[1] += write_blocks(idx, s, out_dir / L["dir"], L["u"])
                    continue
                # coarser level: box mean over f x f px, then the nearest palette colour (RGBA), in row chunks
                m = box_mean(rgba, f, L["w"])
                o = np.empty(m.shape[:2], np.uint8)
                for r in range(0, len(m), 16):
                    dd = ((m[r:r + 16, :, None, :] - palarr[None, None]) ** 2).sum(-1)
                    o[r:r + 16] = dd.argmin(-1)
                lv_idx[f][s * S // f:s * S // f + len(o)] = o
            lo[s * S // F:s * S // F + math.ceil(rows / F)] = box_mean(rgba, F, lo_w)   # low-res copy (straight alpha, like PIL BOX)
            if s % 4 == 0:
                print(f"  {n}: strip {s + 1}/{ny}")
        for L in lv_meta:
            if L["f"] > 1:
                ix = lv_idx.pop(L["f"])
                for by in range(L["ny"]):
                    lv_bytes[L["f"]] += write_blocks(ix[by * S:(by + 1) * S], by, out_dir / L["dir"], L["u"])
        lo_dst = out_dir / f"bg_{n}_lo.webp"
        Image.fromarray(np.rint(lo).astype(np.uint8), "RGBA").save(lo_dst, quality=sk["lo"]["quality"],
                                                                      alpha_quality=sk["lo"]["alpha_quality"], method=6)
        meta["blocks"][n] = {"pal": pal, "w": PW, "h": PH, "b": S, "max": max_blocks, "levels": lv_meta}
        files = {L["f"]: L["nx"] * L["ny"] - len(L["u"]) for L in lv_meta}
        print(f"  {n}: block files per level {files} ({sum(lv_bytes.values()) / 1e6:.1f} MB gzip), palette {len(cols)} x {A}; "
              f"lo {lo_w}x{lo_h} ({lo_dst.stat().st_size / 1e3:.0f} KB, {lo_mb:.1f} MB GPU); at most {max_blocks} blocks resident")
    meta_p.write_text(json.dumps(meta), "utf-8")
    return 0


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--index-only", action="store_true", help="#27: only the index pictures of the existing bg_<style> files (no redraw)")
    ap.add_argument("--city", action="store_true", help="#24: one picture over the whole city frame (config sketch.city), "
                    "placed in --district's map px (the anchor) -> out/tiles/<sketch.city.out>/")
    args = ap.parse_args()
    if not args.district:
        print("12_sketch needs --district (draws around that map)")
        return 1
    cfg = load_config()
    if args.city:
        return city_main(cfg, args)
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
