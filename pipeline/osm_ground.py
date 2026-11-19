"""T36: rasterize OpenStreetMap ground features into a square's render window (class ids, no anti-aliasing).

Used by 02_prepare_scene.py. Raw data: data/raw/osm/*.json (Overpass `out body geom`, 01_fetch_data.py).
The ground is the plane z = 0, so world -> render pixel is one affine map (common.render_frame camera):
every feature is drawn straight in screen pixels -> crisp 1-px edges, lines and stripes, and the result
only depends on global coordinates (same pixels in every square's overlap). Rules + colours: config osm_ground.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import shapely
from PIL import Image, ImageDraw
from pyproj import Transformer
from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.ops import linemerge, polygonize, substring, unary_union

from common import Bbox, view_axes

NUM_RE = re.compile(r"^\s*([0-9]+(?:[.,][0-9]+)?)\s*(m)?\s*$")


@dataclass
class Way:
    id: int
    tags: dict[str, str]
    nodes: list[int]
    xy: np.ndarray  # (n, 2) EPSG:25832

    @property
    def closed(self) -> bool:
        return len(self.nodes) > 3 and self.nodes[0] == self.nodes[-1]


@dataclass
class Osm:
    ways: list[Way]
    areas: list[tuple[dict[str, str], Polygon | MultiPolygon]]  # multipolygon relations
    nodes: dict[int, tuple[dict[str, str], np.ndarray]]  # tagged nodes only


@lru_cache(maxsize=2)
def load_osm(src: Path, crs: str) -> Osm:
    """Overpass JSON -> ways / relation areas / tagged nodes in EPSG:25832."""
    els = json.loads(src.read_text("utf-8"))["elements"]
    tr = Transformer.from_crs("EPSG:4326", crs, always_xy=True)

    def proj(geom: list[dict[str, float] | None]) -> np.ndarray:
        g = [p for p in geom if p]
        x, y = tr.transform([p["lon"] for p in g], [p["lat"] for p in g])
        return np.c_[x, y]

    ways, areas, nodes = [], [], {}
    for e in els:
        tags = e.get("tags", {})
        if e["type"] == "node" and tags:
            x, y = tr.transform(e["lon"], e["lat"])
            nodes[e["id"]] = (tags, np.array([x, y]))
        elif e["type"] == "way" and e.get("geometry") and len(e["geometry"]) >= 2:
            ways.append(Way(e["id"], tags, e.get("nodes", []), proj(e["geometry"])))
        elif e["type"] == "relation" and tags.get("type") == "multipolygon":
            rings: dict[str, list[LineString]] = {"outer": [], "inner": []}
            for m in e.get("members", []):
                if m["type"] == "way" and m.get("geometry"):
                    xy = proj(m["geometry"])
                    if len(xy) >= 2:
                        rings["inner" if m["role"] == "inner" else "outer"].append(LineString(xy))
            area = relation_area(e["id"], rings)
            if area is not None:
                areas.append((tags, area))
    return Osm(ways, areas, nodes)


def _rings_union(lines: list[LineString]) -> Any:
    return unary_union(list(polygonize(linemerge(lines))))


def _rings_union_valid(lines: list[LineString]) -> Any:
    return unary_union([shapely.make_valid(p) for p in polygonize(linemerge(lines))]).buffer(0)


def relation_area(rel_id: int, rings: dict[str, list[LineString]]) -> Polygon | MultiPolygon | None:
    """Outer minus inner rings. Broken OSM rings (self-crossing / overlapping) make GEOS throw:
    then retry with make_valid pieces (valid input takes the first path unchanged). Drops are logged."""
    if not rings["outer"]:
        return None
    try:
        outer = _rings_union(rings["outer"])
        if outer.is_empty:
            return None
        return outer.difference(_rings_union(rings["inner"])) if rings["inner"] else outer
    except shapely.errors.GEOSException as err:
        try:
            outer = _rings_union_valid(rings["outer"])
            if rings["inner"]:
                outer = outer.difference(_rings_union_valid(rings["inner"]))
            outer = shapely.make_valid(outer)
            outer = unary_union([g for g in getattr(outer, "geoms", [outer]) if isinstance(g, (Polygon, MultiPolygon))])
        except shapely.errors.GEOSException as err2:
            print(f"  OSM relation {rel_id}: invalid geometry, dropped ({err2})")
            return None
        if outer.is_empty:
            print(f"  OSM relation {rel_id}: invalid geometry, empty after repair, dropped")
            return None
        print(f"  OSM relation {rel_id}: invalid geometry repaired ({str(err).split(':')[1].strip()})")
        return outer


def find_osm(raw_osm: Path, ext: Bbox, prefix: str = "osm") -> Path:
    """Cached Overpass file <prefix>_*.json whose bbox covers ext (index.json written by 01)."""
    idx = raw_osm / "index.json"
    index = json.loads(idx.read_text("utf-8")) if idx.exists() else {}
    for name, b in index.items():
        if name.startswith(f"{prefix}_") and b[0] <= ext[0] and b[1] <= ext[1] and b[2] >= ext[2] and b[3] >= ext[3] and (raw_osm / name).exists():
            return raw_osm / name
    raise FileNotFoundError(f"no OSM file in {raw_osm} covers {ext}, run 01_fetch_data.py first")


def parse_m(v: str | None) -> float | None:
    m = NUM_RE.match(v or "")
    return float(m[1].replace(",", ".")) if m else None


def skipped(tags: dict[str, str], skip: dict[str, list[str]]) -> bool:
    try:
        if float(tags.get("layer", "0").split(";")[0]) < 0:
            return True
    except ValueError:
        pass
    return any(tags.get(k) in vals for k, vals in skip.items())


class Canvas:
    """Class-id image of one render window + world -> pixel map (PIL coords: pixel centre = integer)."""

    def __init__(self, cfg: dict[str, Any], frame: dict[str, Any]) -> None:
        g = cfg["grid"]
        right, up, _ = view_axes(cfg)
        m = frame["m_per_px"]
        x0, y0, self.w, self.h = frame["px_window"]
        # gx = (p . right) / m, gy = -(p . up) / m with p = world - grid origin (z = 0); minus window, minus 0.5
        a, b, d, e = right[0] / m, right[1] / m, -up[0] / m, -up[1] / m
        self.A = np.array([[a, b], [d, e]])
        self.t = np.array([-(a * g["origin_x"] + b * g["origin_y"]) - x0 - 0.5, -(d * g["origin_x"] + e * g["origin_y"]) - y0 - 0.5])
        self.img = Image.new("L", (self.w, self.h), 0)
        self.draw = ImageDraw.Draw(self.img)
        # world bbox of the window (for culling): invert the 4 corners
        inv = np.linalg.inv(self.A)
        cs = (np.array([[-1, -1], [self.w, -1], [-1, self.h], [self.w, self.h]], float) - self.t) @ inv.T
        self.bbox = (*cs.min(0), *cs.max(0))

    def px(self, xy: np.ndarray) -> list[tuple[float, float]]:
        return [tuple(p) for p in (np.asarray(xy) @ self.A.T + self.t)]

    def scale(self, d: np.ndarray) -> float:
        """Screen px per metre along world direction d (unit)."""
        return float(np.linalg.norm(self.A @ d))

    def visible(self, geom: Any) -> bool:
        b = geom.bounds
        return b[0] < self.bbox[2] and b[2] > self.bbox[0] and b[1] < self.bbox[3] and b[3] > self.bbox[1]

    def fill(self, geom: Polygon | MultiPolygon, cid: int) -> None:
        for poly in getattr(geom, "geoms", [geom]):
            if poly.is_empty or not isinstance(poly, Polygon) or not self.visible(poly):
                continue
            if not poly.interiors:
                self.draw.polygon(self.px(poly.exterior.coords), fill=cid)
                continue
            mask = Image.new("1", (self.w, self.h), 0)  # holes: draw into a mask, then paste
            md = ImageDraw.Draw(mask)
            md.polygon(self.px(poly.exterior.coords), fill=1)
            for ring in poly.interiors:
                md.polygon(self.px(ring.coords), fill=0)
            self.img.paste(cid, mask=mask)

    def line(self, xy: np.ndarray, cid: int) -> None:
        self.draw.line(self.px(xy), fill=cid, width=1)


def area_class(tags: dict[str, str], rules: list[dict[str, Any]], is_way: bool) -> tuple[int, str] | None:
    """(rule index, class) of the first matching area rule. Highway areas on ways need area=yes."""
    for i, r in enumerate(rules):
        for k, vals in r["match"].items():
            if tags.get(k) in vals:
                if is_way and k == "highway" and tags.get("area") != "yes":
                    continue
                return i, r.get("surface_class", {}).get(tags.get("surface", ""), r["class"])
    return None


def road_width(tags: dict[str, str], t: dict[str, Any], og: dict[str, Any]) -> float:
    w = parse_m(tags.get("width")) or parse_m(tags.get("est_width"))
    if w:
        return w
    lanes = parse_m(tags.get("lanes"))
    if lanes and t["class"] in ("road", "road_minor"):
        return lanes * og["roads"]["lane_m"]
    return og["service_width_m"].get(tags.get("service", ""), t["width_m"]) if tags.get("highway") == "service" else t["width_m"]


def dashes(line: LineString, cv: Canvas, mk: dict[str, Any]) -> list[LineString]:
    """Dash pieces along a world line, phase from the way start; each dash >= dash_px on screen."""
    out = []
    pos, n = 0.0, line.length
    while pos < n:
        p0, p1 = line.interpolate(pos), line.interpolate(min(pos + 0.5, n))
        d = np.array([p1.x - p0.x, p1.y - p0.y])
        s = cv.scale(d / max(np.linalg.norm(d), 1e-9))
        k = max(1.0, mk["dash_px"] / (s * mk["dash_m"]))
        dl, gl = mk["dash_m"] * k, mk["gap_m"] * k
        if pos + dl <= n:
            out.append(substring(line, pos, pos + dl))
        pos += dl + gl
    return out


def zebra(cv: Canvas, a: np.ndarray, b: np.ndarray, z: dict[str, Any]) -> list[Polygon]:
    """Stripes across a crossing from a to b (walking direction), parallel to the road."""
    v = b - a
    n = float(np.linalg.norm(v))
    if n < 1e-3:
        return []
    d = v / n
    s = cv.scale(d)
    st, gp = max(z["stripe_m"], z["min_px"] / s), max(z["gap_m"], z["min_px"] / s)
    perp = np.array([-d[1], d[0]]) * z["length_m"] / 2
    out, pos = [], (n - (math.floor((n - st) / (st + gp)) * (st + gp) + st)) / 2  # centred on the road
    while pos + st <= n + 1e-6:
        c0, c1 = a + d * pos, a + d * (pos + st)
        out.append(Polygon([c0 - perp, c1 - perp, c1 + perp, c0 + perp]))
        pos += st + gp
    return out


def wants_zebra(tags: dict[str, str], z: dict[str, Any]) -> bool:
    mk = tags.get("crossing:markings")
    if mk in z["not_markings"] or tags.get("crossing") in ("no", "unmarked", "informal"):
        return False
    return mk in z["markings"] or tags.get("crossing") in z["crossing"]


def rasterize(cfg: dict[str, Any], frame: dict[str, Any], osm: Osm) -> tuple[np.ndarray, list[str], dict[str, int]]:
    """Class-id image (h, w) of the square's render window, class names, feature counts."""
    og = cfg["osm_ground"]
    names = list(og["classes"])
    cid = {n: i for i, n in enumerate(names)}
    cv = Canvas(cfg, frame)
    cv.img.paste(cid[og["base"]], (0, 0, cv.w, cv.h))
    qs = og["buffer_quad_segs"]
    counts: dict[str, int] = {}

    # 1) areas: closed ways + multipolygon relations, by rule order (bottom -> top)
    rules = og["areas"]
    todo: list[tuple[int, float, str, Polygon | MultiPolygon]] = []
    for w in osm.ways:
        if w.closed and not skipped(w.tags, og["skip"]) and (ac := area_class(w.tags, rules, True)):
            poly = Polygon(w.xy)
            if poly.is_valid and cv.visible(poly):
                todo.append((ac[0], -poly.area, ac[1], poly))
    for tags, geom in osm.areas:
        if (ac := area_class(tags, rules, False)) and cv.visible(geom):
            todo.append((ac[0], -geom.area, ac[1], geom))
    for _, _, cls, geom in sorted(todo, key=lambda r: (r[0], r[1])):  # big first inside a rule
        cv.fill(geom, cid[cls])
    counts["areas"] = len(todo)

    # 1b) T39 fountains: stone rim ring + water basin (ways / multipolygons + nodes with a default size)
    fo = og.get("fountains")
    if fo:
        basins = [Polygon(w.xy).buffer(0) for w in osm.ways if w.closed and w.tags.get("amenity") == "fountain"]
        basins += [g for t, g in osm.areas if t.get("amenity") == "fountain"]
        for t, xy in osm.nodes.values():
            if t.get("amenity") == "fountain":
                d = parse_m(t.get("diameter")) or 2 * fo["radius_m"]
                basins.append(shapely.Point(xy).buffer(min(d, fo["max_diameter_m"]) / 2, quad_segs=4))
        basins = [g for g in basins if not g.is_empty and cv.visible(g)]
        for g in basins:
            cv.fill(g.buffer(fo["rim_m"], quad_segs=qs), cid[fo["rim_class"]])
        for g in basins:
            cv.fill(g, cid["water"])
        counts["fountains"] = len(basins)

    # 2) roads (buffered lines) in config type order; 3) rail beds
    types = og["roads"]["types"]
    order = {k: i for i, k in enumerate(types)}
    roads: list[tuple[int, Way, float]] = []
    for w in osm.ways:
        hw = w.tags.get("highway")
        if hw not in types or skipped(w.tags, og["skip"]) or w.tags.get("area") == "yes":
            continue
        line = LineString(w.xy)
        if not cv.visible(line):
            continue
        roads.append((order[hw], w, road_width(w.tags, types[hw], og)))
    roads.sort(key=lambda r: (r[0], r[1].id))
    road_cls: dict[int, str] = {}
    for _, w, width in roads:
        t = types[w.tags["highway"]]
        cls = t["class"]
        if w.tags["highway"] == "footway" and w.tags.get("footway") in og["footway_class"]:
            cls = og["footway_class"][w.tags["footway"]]
            if cls is None:
                continue
        if cls in ("road", "road_minor"):
            cls = og["roads"]["surface_class"].get(w.tags.get("surface", ""), cls)
        road_cls[w.id] = cls
        cv.fill(LineString(w.xy).buffer(width / 2, quad_segs=qs), cid[cls])
    counts["roads"] = len(road_cls)
    tracks = og["tracks"]
    rails = [w for w in osm.ways if w.tags.get("railway") in tracks and not skipped(w.tags, og["skip"]) and cv.visible(LineString(w.xy))]
    for w in rails:
        bed = tracks[w.tags["railway"]].get("bed_m")
        if bed:
            cv.fill(LineString(w.xy).buffer(bed / 2, quad_segs=qs, cap_style="flat"), cid["ballast"])

    # 4) kerbs: road pixels next to paving / green (4-neighbourhood, on the road side)
    k = og["kerb"]
    a = np.asarray(cv.img).copy()
    road = np.isin(a, [cid[c] for c in k["roads"]])
    soft = np.isin(np.pad(a, 1, mode="edge"), [cid[c] for c in k["next_to"]])
    nb = soft[:-2, 1:-1] | soft[2:, 1:-1] | soft[1:-1, :-2] | soft[1:-1, 2:]
    a[road & nb] = cid[k["class"]]
    cv.img = Image.fromarray(a, "L")
    cv.draw = ImageDraw.Draw(cv.img)

    # 5) rails (1 px each, both rails of a track)
    for w in rails:
        half = tracks[w.tags["railway"]]["gauge_m"] / 2
        ln = LineString(w.xy)
        for off in (-half, half):
            o = ln.offset_curve(off)
            for part in getattr(o, "geoms", [o]):
                if not part.is_empty:
                    cv.line(np.asarray(part.coords), cid["rail"])
    counts["rails"] = len(rails)

    # 6) markings: only land on carriageway pixels (never on kerbs, paving, rails)
    mk = og["markings"]
    lay = Image.new("1", (cv.w, cv.h), 0)
    ld = ImageDraw.Draw(lay)
    n_lines = 0
    for _, w, width in roads:
        hw = w.tags["highway"]
        if road_cls.get(w.id) != "road" or hw not in mk["centre_types"]:
            continue
        lanes = parse_m(w.tags.get("lanes"))
        oneway = w.tags.get("oneway") in ("yes", "1", "-1")
        ln = LineString(w.xy)
        if oneway:
            offs = [(i - lanes / 2) * width / lanes for i in range(1, int(lanes))] if lanes and lanes >= 2 else []
        else:
            offs = [0.0] if (lanes is None or lanes >= mk["centre_min_lanes"]) else []
        for off in offs:
            o = ln if off == 0 else ln.offset_curve(off)
            for part in getattr(o, "geoms", [o]):
                for dsh in dashes(part, cv, mk) if not part.is_empty else []:
                    ld.line(cv.px(np.asarray(dsh.coords)), fill=1, width=1)
                    n_lines += 1
    z = mk["zebra"]
    stripes: list[Polygon] = []
    in_way: set[int] = set()
    for w in osm.ways:
        if w.tags.get("footway") == "crossing" or (w.tags.get("highway") in ("footway", "path", "cycleway") and "crossing" in w.tags):
            in_way.update(w.nodes)
            if wants_zebra(w.tags, z) and cv.visible(LineString(w.xy)):
                for p, q in zip(w.xy[:-1], w.xy[1:]):
                    stripes += zebra(cv, p, q, z)
    node_road: dict[int, tuple[Way, int, float]] = {}
    for _, w, width in roads:
        if w.tags["highway"] in z["node_road_types"]:
            for i, nid in enumerate(w.nodes):
                node_road.setdefault(nid, (w, i, width))
    for nid, (tags, xy) in osm.nodes.items():
        if nid in in_way or nid not in node_road or not wants_zebra(tags, z):
            continue
        w, i, width = node_road[nid]
        j0, j1 = max(i - 1, 0), min(i + 1, len(w.xy) - 1)
        d = w.xy[j1] - w.xy[j0]
        d = d / max(np.linalg.norm(d), 1e-9)
        walk = np.array([-d[1], d[0]]) * width / 2
        stripes += zebra(cv, xy - walk, xy + walk, z)
    for s in stripes:
        if cv.visible(s):
            ld.polygon(cv.px(np.asarray(s.exterior.coords)), fill=1)
    counts["dashes"], counts["zebra_stripes"] = n_lines, len(stripes)
    a = np.asarray(cv.img).copy()
    a[np.asarray(lay) & (a == cid["road"])] = cid[mk["class"]]
    return a, names, counts
