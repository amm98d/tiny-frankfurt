"""Prepare per-square scenes: LoD2 buildings -> OBJ, DOP20 -> ground image.

Reads data/raw/{lod2,dop20}. Writes per square to data/scene/<id>/:
  buildings.obj/.mtl  roof + wall polygons, local coords (metres, origin = square centre, z up)
  ground.jpg          orthophoto covering the scene extent, grown to a global JPEG block grid (north up)
  meta.json           origin, extent, counts, params (written last = square done)
Scene extent = ground the square's render can see, incl. tall buildings leaning in (common.render_frame).
"""
from __future__ import annotations

import json
import math
import mmap
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pyvips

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
    tiles = []
    for y in ky:
        for x in kx:
            p = dop_dir / (name_fmt.format(xkm=x * tile_m // 1000, ykm=y * tile_m // 1000) + ".jpg")
            if not p.exists():
                raise FileNotFoundError(f"{p} missing, run 01_fetch_data.py first")
            tiles.append(pyvips.Image.new_from_file(str(p), access="sequential"))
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


def main() -> int:
    args = base_args(__doc__.splitlines()[0]).parse_args()
    cfg = load_config()
    sc, fc = cfg["scene"], cfg["fetch"]
    out_root = path(cfg, "scene")

    squares = resolve_squares(cfg, args)
    todo = [s for s in squares if args.force or not (out_root / s / "meta.json").exists()]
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

    for s in todo:
        ext = extents[s]
        origin = ((ext[0] + ext[2]) / 2, (ext[1] + ext[3]) / 2)
        d = out_root / s
        d.mkdir(parents=True, exist_ok=True)
        inside = [b for b in buildings if ext[0] <= b.centre[0] < ext[2] and ext[1] <= b.centre[1] < ext[3]]
        counts = write_obj(inside, origin, sc["flatten_buildings"], sc["material_rgb"], d)
        gw, gh, gext = write_ground(path(cfg, "raw") / "dop20", ext, sc, fc["dop20_tile_m"], fc["dop20_name"], d / "ground.jpg")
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
        }
        (d / "meta.json").write_text(json.dumps(meta, indent=1), "utf-8")
        print(f"{s}: {counts['buildings']} buildings, {counts['faces']} faces, ground {gw}x{gh} px")
    return 0


if __name__ == "__main__":
    sys.exit(main())
