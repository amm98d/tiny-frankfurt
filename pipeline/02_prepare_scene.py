"""Prepare per-square scenes: LoD2 buildings -> OBJ, DOP20 -> ground image.

Reads data/raw/{lod2,dop20}. Writes per square to data/scene/<id>/:
  buildings.obj/.mtl  roof + wall polygons, local coords (metres, origin = square centre, z up)
  ground.jpg          orthophoto covering the scene extent, grown to a global JPEG block grid (north up)
  trees.json          stylized-tree list (T32): cadastre trees (+ optional DOP20 canopy blobs)
  ground_osm.png/.json  T36: OSM ground class ids IN THE RENDER WINDOW (osm_ground.py) + class names, counts
  facade_styles.json  T38: building id -> [facade class/style, forced] from OSM building tags + overrides (osm_buildings.py)
  street.json         T39: static street objects (cars, lamps, benches, shelters, parasols, boats, ...) in the extent (osm_street.py)
  meta.json           origin, extent, counts, params (written last = square done)
Scene extent = ground the square's render can see, incl. tall buildings leaning in (common.render_frame).
--osm-only: only (re)draw ground_osm.* + facade_styles.json + street.json (fast; buildings / photo / trees untouched).
"""
from __future__ import annotations

import csv
import json
import math
import mmap
import re
import sys
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pyvips

import osm_buildings
import osm_ground
import osm_street
from PIL import Image, ImageDraw

from common import Bbox, base_args, intersects, load_config, path, render_frame, resolve_squares, square_bbox, union_bbox

BUILDING_RE = re.compile(rb'<bldg:Building gml:id="([^"]+)".*?</bldg:Building>', re.S)
SURFACE_RE = re.compile(rb"<bldg:(RoofSurface|WallSurface|GroundSurface)\b.*?</bldg:\1>", re.S)
POSLIST_RE = re.compile(rb"<gml:posList[^>]*>([^<]+)</gml:posList>")

Ring = list[tuple[float, float, float]]


@dataclass
class Building:
    gid: str
    faces: dict[str, list[Ring]] = field(default_factory=dict)  # material -> rings
    base_z: float = 0.0
    centre: tuple[float, float] = (0.0, 0.0)
    footprint: list[Ring] = field(default_factory=list)  # GroundSurface rings (may be empty)


def parse_ring(raw: bytes) -> Ring:
    v = [float(t) for t in raw.split()]
    ring = list(zip(v[0::3], v[1::3], v[2::3]))
    return ring[:-1] if ring[0] == ring[-1] else ring  # GML rings repeat the first point


def load_buildings(gml_files: list[Path], area: Bbox, materials: dict[str, str]) -> list[Building]:
    """All buildings whose footprint centre lies in area (regex scan, no full XML parse)."""
    out: dict[str, Building] = {}
    for gml in gml_files:
        print(f"  parse {gml.name}")
        with gml.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            for bm in BUILDING_RE.finditer(mm):
                b = Building(bm[1].decode())
                ground: list[Ring] = []
                for sm in SURFACE_RE.finditer(bm[0]):
                    rings = [parse_ring(p[1]) for p in POSLIST_RE.finditer(sm[0])]
                    kind = sm[1].decode()
                    if kind == "GroundSurface":
                        ground += rings
                    else:
                        b.faces.setdefault(materials[kind], []).extend(rings)
                pts = [p for r in (ground or [r for rs in b.faces.values() for r in rs]) for p in r]
                if not pts:
                    continue
                b.base_z = min(p[2] for p in pts)
                b.footprint = ground
                b.centre = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
                if area[0] <= b.centre[0] < area[2] and area[1] <= b.centre[1] < area[3]:
                    out.setdefault(b.gid, b)
    return list(out.values())


def write_obj(buildings: list[Building], origin: tuple[float, float], flatten: bool, colors: dict[str, list[float]], d: Path) -> dict[str, int]:
    """One OBJ object per building, polygons as n-gons, one material per surface kind."""
    counts = {"buildings": len(buildings), "faces": 0, "vertices": 0}
    ox, oy = origin
    with (d / "buildings.mtl").open("w", encoding="utf-8") as m:
        for name, rgb in colors.items():
            m.write(f"newmtl {name}\nKd {rgb[0]} {rgb[1]} {rgb[2]}\n\n")
    with (d / "buildings.obj").open("w", encoding="utf-8") as f:
        f.write("mtllib buildings.mtl\n")
        n = 0
        for b in buildings:
            dz = b.base_z if flatten else 0.0
            f.write(f"o {b.gid}\n")
            for mat, rings in b.faces.items():
                f.write(f"usemtl {mat}\n")
                for ring in rings:
                    if len(ring) < 3:
                        continue
                    for x, y, z in ring:
                        f.write(f"v {x - ox:.3f} {y - oy:.3f} {z - dz:.3f}\n")
                    f.write("f " + " ".join(str(n + i + 1) for i in range(len(ring))) + "\n")
                    n += len(ring)
                    counts["faces"] += 1
        counts["vertices"] = n
    return counts


def write_ground(
    dop_dir: Path, extent: Bbox, sc: dict[str, Any], tile_m: int, name_fmt: str, dest: Path
) -> tuple[int, int, Bbox]:
    """Join the 1 km DOP20 tiles covering extent, crop, resample to ground_m_per_px.

    The crop is grown to a GLOBAL grid of ground_jpeg_block_px pixels (T30): then every JPEG block
    holds the same photo pixels in every square, encodes identically, and neighbours get identical
    ground + roof colours (no seams). Returns image size and the exact ground extent.
    """
    blk = sc["ground_jpeg_block_px"] * sc["ground_m_per_px"]
    lo = [round(math.floor(v / blk) * blk, 6) for v in extent[:2]]
    hi = [round(math.ceil(v / blk) * blk, 6) for v in extent[2:]]
    extent = (lo[0], lo[1], hi[0], hi[1])
    kx = range(math.floor(extent[0] / tile_m), math.ceil(extent[2] / tile_m))
    ky = range(math.ceil(extent[3] / tile_m) - 1, math.floor(extent[1] / tile_m) - 1, -1)  # north first
    tiles: list[pyvips.Image | None] = []
    for y in ky:
        for x in kx:
            p = dop_dir / (name_fmt.format(xkm=x * tile_m // 1000, ykm=y * tile_m // 1000) + ".jpg")
            if p.exists():
                tiles.append(pyvips.Image.new_from_file(str(p), access="sequential"))
            elif sc.get("dop20_missing_rgb"):  # #24: tile outside Frankfurt (not in the city's DOP20 ZIP)
                print(f"  {p.name} missing (outside Frankfurt): flat colour {sc['dop20_missing_rgb']}")
                tiles.append(None)
            else:
                raise FileNotFoundError(f"{p} missing, run 01_fetch_data.py first")
    ref = next((t for t in tiles if t is not None), None)
    if ref is None:
        raise FileNotFoundError(f"no DOP20 tile for {extent}, run 01_fetch_data.py first")
    flat = (pyvips.Image.black(ref.width, ref.height) + sc.get("dop20_missing_rgb", [0, 0, 0])).cast(ref.format)
    tiles = [flat.copy(interpretation=ref.interpretation) if t is None else t for t in tiles]
    mosaic = pyvips.Image.arrayjoin(tiles, across=len(kx))
    src_m = tile_m / tiles[0].width  # 0.2 m/px for DOP20
    left = round((extent[0] - kx[0] * tile_m) / src_m)
    top = round(((ky[0] + 1) * tile_m - extent[3]) / src_m)
    w, h = round((extent[2] - extent[0]) / src_m), round((extent[3] - extent[1]) / src_m)
    img = mosaic.crop(left, top, w, h)
    if sc["ground_m_per_px"] != src_m:
        img = img.resize(src_m / sc["ground_m_per_px"], kernel="lanczos3")
    img.write_to_file(str(dest), Q=sc["ground_jpeg_quality"])
    return img.width, img.height, extent


# --- trees (T32) ----------------------------------------------------------------------------
Tree = tuple[float, float, float, float, int]  # x, y (EPSG:25832), crown diameter m, height m, seed


def tree_seed(key: str) -> int:
    """Stable per-tree seed (crc32, never Python hash): same tree = same look in every square."""
    return zlib.crc32(key.encode("utf-8"))


def load_cadastre(cfg: dict[str, Any], area: Bbox) -> list[Tree]:
    """Baumkataster trees in area. Missing / zero / absurd sizes -> defaults, clamped to config ranges."""
    t, tc = cfg["trees"], cfg["trees"]["cadastre"]
    src = path(cfg, "raw") / "trees" / tc["file"]
    if not src.exists():
        raise FileNotFoundError(f"{src} missing, run 01_fetch_data.py first")
    col = tc["columns"]

    def num(v: str) -> float:
        try:
            return float(v.replace(",", "."))
        except ValueError:
            return 0.0

    def size(v: str, default: float, lo_hi: list[float]) -> float:
        f = num(v)
        return min(max(f if f > 0 else default, lo_hi[0]), lo_hi[1])

    out: list[Tree] = []
    with src.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f, delimiter=tc["delimiter"]):
            x, y = num(r[col["x"]]), num(r[col["y"]])
            if not (area[0] <= x < area[2] and area[1] <= y < area[3]):
                continue
            d = size(r[col["crown_m"]], t["default_crown_m"], t["crown_m_range"])
            h = size(r[col["height_m"]], t["default_height_m"], t["height_m_range"])
            tid = r.get(col["id"], r.get(col.get("id_alt", ""), ""))   # #38: the city fixed its "Objelt" typo
            out.append((x, y, d, h, tree_seed("c" + tid)))
    return out


def footprint_mask(buildings: list[Building], ext: Bbox, m: float) -> np.ndarray:
    """Bool raster (row 0 = north) of building footprints over ext, m metres per pixel."""
    w, h = math.ceil((ext[2] - ext[0]) / m), math.ceil((ext[3] - ext[1]) / m)
    img = Image.new("1", (w, h), 0)
    draw = ImageDraw.Draw(img)
    for b in buildings:
        for ring in b.footprint:
            if len(ring) >= 3:
                draw.polygon([((x - ext[0]) / m, (ext[3] - y) / m) for x, y, _ in ring], fill=1)
    return np.asarray(img, bool)


def in_mask(mask: np.ndarray, ext: Bbox, m: float, pts: list[Tree]) -> np.ndarray:
    x, y = np.array([p[0] for p in pts]), np.array([p[1] for p in pts])
    c, r = ((x - ext[0]) / m).astype(int), ((ext[3] - y) / m).astype(int)
    ok = (c >= 0) & (c < mask.shape[1]) & (r >= 0) & (r < mask.shape[0])
    hit = np.zeros(len(pts), bool)
    hit[ok] = mask[r[ok], c[ok]]
    return hit


def canopy_blobs(ground: Path, gext: Bbox, sc: dict[str, Any], cc: dict[str, Any], known: list[Tree]) -> list[Tree]:
    """Tree blobs where the photo looks like canopy and no cadastre tree is near.

    Features per JPEG block (ground_jpeg_block_px on the global grid, so a block gives the same answer
    in every square): share of green pixels, mean + std of luminance. Candidate = n x n blocks, aligned
    to global block indices that are multiples of n, with >= min_blocks canopy blocks.
    """
    rgb = np.asarray(Image.open(ground).convert("RGB"), np.float32) / 255
    bp = sc["ground_jpeg_block_px"]
    bm = bp * sc["ground_m_per_px"]
    hb, wb = rgb.shape[0] // bp, rgb.shape[1] // bp
    rgb = rgb[: hb * bp, : wb * bp]
    green = (2 * rgb[..., 1] - rgb[..., 0] - rgb[..., 2]) / (rgb.sum(-1) + 1e-6) > cc["green_exg"]
    lum = rgb @ np.array([0.2126, 0.7152, 0.0722], np.float32)

    def blocks(a: np.ndarray) -> np.ndarray:
        return a.reshape(hb, bp, wb, bp).swapaxes(1, 2).reshape(hb, wb, bp * bp)

    lb = blocks(lum)
    canopy = (blocks(green).mean(-1) >= cc["green_frac"]) & (lb.mean(-1) <= cc["lum_max"]) & (lb.std(-1) >= cc["std_min"])
    gx0, gy0 = round(gext[0] / bm), round(gext[3] / bm)  # global block index of column 0 / north edge
    n = cc["block_blocks"]
    k = np.array([(t[0], t[1], t[2] / 2) for t in known]).reshape(-1, 3)
    out: list[Tree] = []
    for r in range(gy0 % n, hb - n + 1, n):  # global row index = gy0 - r (counts down to the south)
        for c in range((-gx0) % n, wb - n + 1, n):
            if canopy[r : r + n, c : c + n].sum() < cc["min_blocks"]:
                continue
            x, y = (gx0 + c + n / 2) * bm, (gy0 - r - n / 2) * bm
            if (np.hypot(k[:, 0] - x, k[:, 1] - y) < k[:, 2] + cc["clear_m"]).any():
                continue
            seed = tree_seed(f"g{gx0 + c}_{gy0 - r}")
            rng = np.random.default_rng(seed)  # seeded by global cell: same blob in every square
            j, sv = cc["jitter_m"], cc["size_var"]
            x, y = x + rng.uniform(-j, j), y + rng.uniform(-j, j)
            out.append((x, y, cc["crown_m"] * rng.uniform(1 - sv, 1 + sv), cc["height_m"] * rng.uniform(1 - sv, 1 + sv), seed))
    return out


def write_trees(cfg: dict[str, Any], cadastre: list[Tree], inside: list[Building], ext: Bbox, origin: tuple[float, float], d: Path, gext: Bbox) -> dict[str, int]:
    """trees.json: [x, y, crown_m (drawn size), height_m, seed] in local coords, centre inside ext."""
    t = cfg["trees"]
    m = t["footprint_m_per_px"]
    trees = [tr for tr in cadastre if ext[0] <= tr[0] < ext[2] and ext[1] <= tr[1] < ext[3]]
    counts = {"cadastre": len(trees)}
    mask = footprint_mask(inside, ext, m) if (t["drop_in_building"] or t["canopy"]["enabled"]) else None
    if t["drop_in_building"] and trees:
        trees = [tr for tr, hit in zip(trees, in_mask(mask, ext, m, trees)) if not hit]
    counts["dropped_in_building"] = counts["cadastre"] - len(trees)
    blobs: list[Tree] = []
    if t["canopy"]["enabled"]:
        blobs = [b for b in canopy_blobs(d / "ground.jpg", gext, cfg["scene"], t["canopy"], trees) if ext[0] <= b[0] < ext[2] and ext[1] <= b[1] < ext[3]]
        if blobs:
            blobs = [b for b, hit in zip(blobs, in_mask(mask, ext, m, blobs)) if not hit]
    counts["canopy"] = len(blobs)
    ox, oy = origin
    rows = [[round(x - ox, 2), round(y - oy, 2), round(dd * t["crown_scale"], 2), round(h, 2), sd] for x, y, dd, h, sd in trees + blobs]
    (d / "trees.json").write_text(json.dumps({"columns": ["x", "y", "crown_m", "height_m", "seed"], "trees": rows}), "utf-8")
    return counts


def write_osm_ground(cfg: dict[str, Any], s: str, d: Path) -> None:
    """T36: OSM ground class ids in the square's render window -> ground_osm.png (+ .json, written last)."""
    frame = render_frame(cfg, s)
    osm = osm_ground.load_osm(osm_ground.find_osm(path(cfg, "raw") / "osm", frame["ground_extent"]), cfg["crs"])
    ids, names, counts = osm_ground.rasterize(cfg, frame, osm)
    (d / "ground_osm.json").unlink(missing_ok=True)
    Image.fromarray(ids, "L").save(d / "ground_osm.png", optimize=True)
    info = {"classes": names, "px_window": frame["px_window"], "counts": counts}
    (d / "ground_osm.json").write_text(json.dumps(info, indent=1), "utf-8")
    print(f"{s}: OSM ground {counts}")


def write_facade_styles(cfg: dict[str, Any], s: str, d: Path) -> None:
    """T38: facade class per building (needs buildings.obj + meta.json of this square)."""
    src = osm_ground.find_osm(path(cfg, "raw") / "osm", render_frame(cfg, s)["ground_extent"], "buildings")
    print(f"{s}: facade styles {osm_buildings.write(cfg, d, src)}")


def write_street(cfg: dict[str, Any], s: str, d: Path) -> None:
    """T39: street objects (placed once per cached OSM file, osm_street.py) whose centre is near this square's extent."""
    raw = path(cfg, "raw") / "osm"
    ext = render_frame(cfg, s)["ground_extent"]
    srcs = [osm_ground.find_osm(raw, ext, k) for k in ("osm", "street", "buildings")]
    idx = json.loads((raw / "index.json").read_text("utf-8"))
    fb = tuple(idx[srcs[0].name])
    trees = load_cadastre(cfg, fb) if cfg["trees"]["cadastre"]["enabled"] else []
    t = cfg["trees"]
    tarr = np.array([(x, y, dd * t["crown_scale"] / 2) for x, y, dd, _, _ in trees], np.float64).reshape(-1, 3)
    objs = osm_street.place_all(cfg, *srcs, tarr)
    m = cfg["street"]["extent_margin_m"]
    mine = [o for o in objs if ext[0] - m <= o["x"] < ext[2] + m and ext[1] - m <= o["y"] < ext[3] + m]
    (d / "street.json").write_text(json.dumps({"objects": mine}, separators=(",", ":")), "utf-8")
    print(f"{s}: street objects {osm_street.counts(mine)}")


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--osm-only", action="store_true", help="only (re)draw ground_osm.* (T36)")
    args = ap.parse_args()
    cfg = load_config()
    sc, fc = cfg["scene"], cfg["fetch"]
    out_root = path(cfg, "scene")

    squares = resolve_squares(cfg, args)
    osm_on = cfg["osm_ground"]["enabled"]
    if osm_on:
        for s in squares:
            if args.force or args.osm_only or not (out_root / s / "ground_osm.json").exists():
                (out_root / s).mkdir(parents=True, exist_ok=True)
                write_osm_ground(cfg, s, out_root / s)
    fac_on = cfg["facades"]["enabled"]
    if fac_on:
        for s in squares:
            d = out_root / s
            if (d / "meta.json").exists() and (args.force or args.osm_only or not (d / "facade_styles.json").exists()):
                write_facade_styles(cfg, s, d)
    if cfg.get("street", {}).get("enabled"):
        for s in squares:
            d = out_root / s
            if args.force or args.osm_only or not (d / "street.json").exists():
                d.mkdir(parents=True, exist_ok=True)
                write_street(cfg, s, d)
    if args.osm_only:
        return 0
    want = ["meta.json"] + (["trees.json"] if cfg["trees"]["cadastre"]["enabled"] else [])
    todo = [s for s in squares if args.force or not all((out_root / s / f).exists() for f in want)]
    for s in sorted(set(squares) - set(todo)):
        print(f"skip {s} (exists)")
    if not todo:
        return 0

    extents = {s: render_frame(cfg, s)["ground_extent"] for s in todo}
    area = union_bbox(list(extents.values()))
    lod2_dir = path(cfg, "raw") / "lod2"
    index = json.loads((lod2_dir / "index.json").read_text("utf-8"))
    gmls = [lod2_dir / f"{n}.gml" for n, e in index.items() if intersects(tuple(e["bbox"]), area)]
    missing = [g.name for g in gmls if not g.exists()]
    if missing:
        raise FileNotFoundError(f"missing {missing}, run 01_fetch_data.py first")
    print("LoD2:")
    buildings = load_buildings(gmls, area, sc["materials"])
    print(f"  {len(buildings)} buildings in area")
    cadastre = load_cadastre(cfg, area) if cfg["trees"]["cadastre"]["enabled"] else []
    print(f"  {len(cadastre)} cadastre trees in area")

    for s in todo:
        ext = extents[s]
        origin = ((ext[0] + ext[2]) / 2, (ext[1] + ext[3]) / 2)
        d = out_root / s
        d.mkdir(parents=True, exist_ok=True)
        inside = [b for b in buildings if ext[0] <= b.centre[0] < ext[2] and ext[1] <= b.centre[1] < ext[3]]
        counts = write_obj(inside, origin, sc["flatten_buildings"], sc["material_rgb"], d)
        (d / "meta.json").unlink(missing_ok=True)  # written last again: marks the square done
        gw, gh, gext = write_ground(path(cfg, "raw") / "dop20", ext, sc, fc["dop20_tile_m"], fc["dop20_name"], d / "ground.jpg")
        tcounts = write_trees(cfg, cadastre, inside, ext, origin, d, gext) if cfg["trees"]["cadastre"]["enabled"] else {}
        half = ((ext[2] - ext[0]) / 2, (ext[3] - ext[1]) / 2)
        meta = {
            "square": s,
            "crs": cfg["crs"],
            "origin": origin,  # EPSG:25832 point that is (0, 0) in local coords
            "square_bbox": square_bbox(cfg, s),
            "extent": ext,
            "extent_local": [-half[0], -half[1], half[0], half[1]],
            "flatten_buildings": sc["flatten_buildings"],
            "ground": {"file": "ground.jpg", "px": [gw, gh], "m_per_px": sc["ground_m_per_px"], "extent": gext},
            **counts,
            "trees": tcounts,
        }
        (d / "meta.json").write_text(json.dumps(meta, indent=1), "utf-8")
        if fac_on:
            write_facade_styles(cfg, s, d)
        print(f"{s}: {counts['buildings']} buildings, {counts['faces']} faces, ground {gw}x{gh} px, trees {tcounts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
