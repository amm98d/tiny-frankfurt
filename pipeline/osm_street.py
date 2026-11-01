"""T39: static street objects from OpenStreetMap (+ seeded rules where OSM has nothing). Config: street.

Used by 02_prepare_scene.py -> data/scene/<id>/street.json. Objects are placed ONCE for a whole cached OSM file
(ground + street + buildings queries, data/raw/osm/) in a fixed global order, and every choice is a crc32 hash of a
global key (way id + slot, rounded position) -> an object only depends on global data and looks the same in every
square (seams). Object = dict, world coords EPSG:25832, heading h in degrees (long axis, counter-clockwise from east):
  3D (blender/render_square.street_objects): car, shelter, column, parasol, boat
  2D (shader_style.street_sprites): lamp + config street.sprites kinds (bench, waste_basket, bollard, ...)
"""
from __future__ import annotations

import math
import zlib
from pathlib import Path
from typing import Any

import numpy as np
import shapely
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import nearest_points, unary_union

from osm_ground import Osm, Way, load_osm, parse_m, road_width, skipped

Obj = dict[str, Any]


def u01(*key: Any) -> float:
    """Deterministic 0..1 from a global key (crc32, never Python hash)."""
    return zlib.crc32("|".join(str(k) for k in key).encode("utf-8")) / 2**32


def weighted(u: float, weights: list[float]) -> int:
    c = np.cumsum(weights) / sum(weights)
    return int(min(np.searchsorted(c, u, side="right"), len(weights) - 1))


def rect(x: float, y: float, h_deg: float, length: float, width: float) -> Polygon:
    a = math.radians(h_deg)
    e, f = np.array([math.cos(a), math.sin(a)]) * length / 2, np.array([-math.sin(a), math.cos(a)]) * width / 2
    c = np.array([x, y])
    return Polygon([c - e - f, c + e - f, c + e + f, c - e + f])


def heading(d: np.ndarray) -> float:
    return math.degrees(math.atan2(d[1], d[0]))


class Grid:
    """Placed footprints in a coarse world grid (collision tests between our own objects)."""

    def __init__(self, cell: float = 10.0) -> None:
        self.cell, self.cells = cell, {}

    def _keys(self, g: Any) -> list[tuple[int, int]]:
        b = g.bounds
        c = self.cell
        return [(i, j) for i in range(math.floor(b[0] / c), math.floor(b[2] / c) + 1) for j in range(math.floor(b[1] / c), math.floor(b[3] / c) + 1)]

    def hits(self, g: Any) -> bool:
        return any(o.intersects(g) for k in self._keys(g) for o in self.cells.get(k, []))

    def add(self, g: Any) -> None:
        for k in self._keys(g):
            self.cells.setdefault(k, []).append(g)


class Ctx:
    """Global geometry from the cached OSM files that placement rules test against."""

    def __init__(self, cfg: dict[str, Any], ground: Osm, street: Osm, bld: Osm, trees: np.ndarray) -> None:
        sc, og = cfg["street"], cfg["osm_ground"]
        self.cfg, self.sc, self.og = cfg, sc, og
        self.ground, self.street = ground, street
        self.trees = trees.reshape(-1, 3)  # x, y, crown radius
        types = og["roads"]["types"]
        self.roads: list[tuple[Way, float]] = []  # drivable ways + carriageway width
        self.walk: list[Any] = []  # footways / plazas (cafe parasols)
        for w in sorted(ground.ways, key=lambda w: w.id):
            hw = w.tags.get("highway")
            if hw not in types or skipped(w.tags, og["skip"]):
                continue
            if w.tags.get("area") == "yes":
                if w.closed and hw in ("pedestrian", "footway"):
                    self.walk.append(Polygon(w.xy).buffer(0))
                continue
            width = road_width(w.tags, types[hw], og)
            if hw in sc["drivable"]:
                self.roads.append((w, width))
            elif types[hw]["class"] in ("footpath", "plaza"):
                self.walk.append(LineString(w.xy).buffer(max(width, 1.0) / 2, quad_segs=2))
        self.road_buf = [LineString(w.xy).buffer(width / 2, quad_segs=2) for w, width in self.roads]
        self.road_tree = shapely.STRtree(self.road_buf)
        self.lines = [LineString(w.xy) for w, _ in self.roads]

        # areas by kind
        def areas(pred: Any) -> list[Any]:
            out = [Polygon(w.xy).buffer(0) for w in ground.ways if w.closed and pred(w.tags)]
            return out + [a.buffer(0) for t, a in ground.areas if pred(t)]

        self.water = unary_union(areas(lambda t: t.get("natural") == "water" or t.get("waterway") == "riverbank"))
        self.plazas = areas(lambda t: t.get("place") == "square" or (t.get("highway") == "pedestrian" and t.get("area") == "yes") or
                            ("place" not in t and t.get("highway") == "pedestrian"))
        self.walk += self.plazas
        self.walk_tree = shapely.STRtree(self.walk)
        self.platforms = areas(lambda t: t.get("railway") == "platform" or t.get("public_transport") == "platform" or t.get("highway") == "platform")
        fountains = areas(lambda t: t.get("amenity") == "fountain")
        self.fountain_pts = [Point(xy) for t, xy in ground.nodes.values() if t.get("amenity") == "fountain"] + [f.centroid for f in fountains]
        self.bld = [p for _, p in self._buildings(bld)]
        self.bld_tree = shapely.STRtree(self.bld)
        self.rails = [LineString(w.xy) for w in ground.ways if w.tags.get("railway") in og["tracks"] and not skipped(w.tags, og["skip"])]
        cl = sc["clear"]
        rail_buf = [r.buffer(og["tracks"]["tram"]["gauge_m"] / 2 + cl["rail_m"], quad_segs=2) for r in self.rails]
        cross = [Point(xy).buffer(cl["crossing_m"], quad_segs=2) for t, xy in ground.nodes.values() if t.get("highway") == "crossing" or "crossing" in t]
        cross += [LineString(w.xy).buffer(cl["crossing_m"] / 2, quad_segs=2) for w in ground.ways if w.tags.get("footway") == "crossing"]
        stops = [Point(xy).buffer(cl["stop_m"], quad_segs=2) for t, xy in street.nodes.values()
                 if t.get("public_transport") in ("stop_position", "platform") or t.get("highway") == "bus_stop" or t.get("railway") == "tram_stop"]
        plats = [p.buffer(cl["platform_m"]) for p in self.platforms]
        plats += [LineString(w.xy).buffer(1.5 + cl["platform_m"]) for w in street.ways if w.tags.get("public_transport") == "platform" and not w.closed]
        # junctions: node degree over drivable ways (way end = 1, middle = 2) >= 3; plain way splits have 2
        deg: dict[int, int] = {}
        pos: dict[int, np.ndarray] = {}
        for w, _ in self.roads:
            if len(w.nodes) != len(w.xy):
                continue
            for i, n in enumerate(w.nodes):
                deg[n] = deg.get(n, 0) + (1 if i in (0, len(w.nodes) - 1) else 2)
                pos[n] = w.xy[i]
        self.junctions = [pos[n] for n, k in deg.items() if k >= 3]
        junc = [Point(p).buffer(cl["junction_m"], quad_segs=2) for p in self.junctions]
        self.car_block = [*rail_buf, *cross, *stops, *plats, *junc, *self.plazas, *self.bld, *(f.buffer(1.0) for f in fountains)]
        if not self.water.is_empty:
            self.car_block.append(self.water)
        self.car_tree = shapely.STRtree(self.car_block)
        self.rail_tree = shapely.STRtree(rail_buf) if rail_buf else None
        self.junc_tree = shapely.STRtree(junc) if junc else None

    @staticmethod
    def _buildings(bld: Osm) -> list[tuple[dict[str, str], Any]]:
        out = [(w.tags, Polygon(w.xy)) for w in bld.ways if w.closed and "building" in w.tags]
        out += [(t, a) for t, a in bld.areas if "building" in t]
        return [(t, p.buffer(0)) for t, p in out if not p.is_empty]

    def in_building(self, g: Any) -> bool:
        return len(self.bld_tree.query(g, predicate="intersects")) > 0

    def on_road(self, g: Any) -> bool:
        return len(self.road_tree.query(g, predicate="intersects")) > 0

    def in_water(self, g: Any) -> bool:
        return not self.water.is_empty and self.water.intersects(g)

    def nearest_dir(self, p: Point, max_m: float, lines: list[LineString] | None = None) -> tuple[np.ndarray, np.ndarray] | None:
        """(unit tangent, nearest point) of the nearest drivable way (or given lines) within max_m."""
        cands = lines if lines is not None else self.lines
        best, bd = None, max_m
        for ln in cands:
            d = ln.distance(p)
            if d < bd:
                best, bd = ln, d
        if best is None:
            return None
        s = best.project(p)
        a, b = best.interpolate(max(s - 1, 0)), best.interpolate(min(s + 1, best.length))
        t = np.array([b.x - a.x, b.y - a.y])
        n = float(np.linalg.norm(t))
        q = best.interpolate(s)
        return (t / n if n > 1e-9 else np.array([1.0, 0.0])), np.array([q.x, q.y])

    def near_lines(self, p: Point, max_m: float) -> list[LineString]:
        idx = self.road_tree.query(p.buffer(max_m))
        return [self.lines[i] for i in idx]


# --- cars -----------------------------------------------------------------------------------


def side_rule(tags: dict[str, str], side: str, cc: dict[str, Any]) -> tuple[str, str] | None:
    """(where, orientation) for one side from parking:<side> (new scheme) or parking:lane:<side> (old)."""
    v = tags.get(f"parking:{side}", tags.get("parking:both"))
    o = tags.get(f"parking:{side}:orientation", tags.get("parking:both:orientation"))
    if v is None:
        old = tags.get(f"parking:lane:{side}", tags.get("parking:lane:both"))
        if old not in ("parallel", "diagonal", "perpendicular"):
            return None
        pos = tags.get(f"parking:lane:{side}:{old}", tags.get(f"parking:lane:both:{old}", "on_street"))
        v, o = {"on_street": "lane"}.get(pos, pos), old
    for where in ("lane", "half_on_kerb", "on_kerb", "street_side"):
        if v in cc[where]:
            o = o if o in ("parallel", "diagonal", "perpendicular") else "parallel"
            if where == "lane" and o != "parallel":
                where = "street_side"  # angled rows do not fit inside a drawn carriageway
            return where, o
    return None


def car(ctx: Ctx, key: tuple[Any, ...], x: float, y: float, h: float) -> Obj:
    cc = ctx.sc["cars"]
    s = cc["size_m"]
    if u01(*key, "van") < cc["van"]["share"]:
        vn = cc["van"]
        return {"k": "car", "x": x, "y": y, "h": h, "L": vn["length"], "W": vn["width"], "H": vn["body_h"], "cabin": 0.0,
                "col": vn["hex"][int(u01(*key, "vc") * len(vn["hex"]))]}
    length = s["length"][0] + (s["length"][1] - s["length"][0]) * u01(*key, "len")
    cab = s["cabin"][0] + (s["cabin"][1] - s["cabin"][0]) * u01(*key, "cab")
    return {"k": "car", "x": x, "y": y, "h": h, "L": round(length, 2), "W": s["width"], "H": s["body_h"], "cabin": round(cab, 3),
            "col": cc["hex"][weighted(u01(*key, "col"), cc["weights"])]}


def try_car(ctx: Ctx, placed: Grid, out: list[Obj], key: tuple[Any, ...], x: float, y: float, h: float, share: float) -> None:
    if u01(*key, "occ") >= share:
        return
    o = car(ctx, key, x, y, h)
    fp = rect(x, y, h, o["L"], o["W"])
    if len(ctx.car_tree.query(fp, predicate="intersects")) or placed.hits(fp.buffer(0.15)):
        return
    placed.add(fp)
    out.append(o)


def street_cars(ctx: Ctx, placed: Grid, out: list[Obj]) -> None:
    cc, cl = ctx.sc["cars"], ctx.sc["clear"]
    fb_service = [s or None for s in cc["fallback_service"]]
    for w, width in ctx.roads:
        tags = w.tags
        rules = {side: side_rule(tags, side, cc) for side in ("left", "right")}
        share = cc["occupancy"]["street"]
        if not any(rules.values()):
            hw = tags["highway"]
            tagged = any(k.startswith("parking") for k in tags)
            if tagged or not (hw in cc["fallback_types"] or (hw == "service" and tags.get("service") in fb_service)):
                continue
            rules = {"left": ("lane", "parallel"), "right": ("lane", "parallel")}
            share = cc["occupancy"]["fallback"]
        ln = LineString(w.xy)
        n = ln.length
        for side, rule in rules.items():
            if not rule:
                continue
            where, orient = rule
            pitch, depth = cc["pitch_m"][orient], cc["depth_m"][orient]
            half = width / 2
            off = {"lane": half - depth / 2 - cc["kerb_gap_m"], "half_on_kerb": half,
                   "on_kerb": half + depth / 2 + cc["kerb_gap_m"], "street_side": half + depth / 2 + cc["kerb_gap_m"]}[where]
            sign = 1.0 if side == "left" else -1.0
            usable = n - 2 * cl["end_m"]
            if usable < pitch:
                continue
            k = int(usable // pitch)
            s0 = cl["end_m"] + (usable - k * pitch) / 2 + pitch / 2
            for i in range(k):
                s = s0 + i * pitch
                a, b = ln.interpolate(max(s - 1, 0)), ln.interpolate(min(s + 1, n))
                t = np.array([b.x - a.x, b.y - a.y])
                t /= max(float(np.linalg.norm(t)), 1e-9)
                nrm = np.array([-t[1], t[0]]) * sign
                c = ln.interpolate(s)
                p = np.array([c.x, c.y]) + nrm * off
                h = heading(t if side == "right" else -t)
                if orient == "perpendicular":
                    h = heading(nrm) + (180 if u01(w.id, side, i, "flip") < 0.5 else 0)
                elif orient == "diagonal":
                    h = heading(t) + 45 * (1 if side == "left" else -1) + 180 * (u01(w.id, side, i, "flip") < 0.5)
                try_car(ctx, placed, out, ("w", w.id, side, i), float(p[0]), float(p[1]), h, share)


def lot_cars(ctx: Ctx, placed: Grid, out: list[Obj]) -> None:
    """amenity=parking areas: perpendicular stalls along parking_aisle ways inside the lot, else rows on the lot's own axes."""
    cc = ctx.sc["cars"]
    lots: list[tuple[int, dict[str, str], Any]] = [(w.id, w.tags, Polygon(w.xy).buffer(0)) for w in ctx.ground.ways
                                                   if w.closed and w.tags.get("amenity") == "parking"]
    lots += [(i, t, a) for i, (t, a) in enumerate(ctx.ground.areas) if t.get("amenity") == "parking"]
    aisles = [LineString(w.xy) for w, _ in ctx.roads if w.tags.get("service") == "parking_aisle"]
    aisle_tree = shapely.STRtree(aisles) if aisles else None
    sw, sl = cc["stall_m"]
    for lid, tags, poly in sorted(lots, key=lambda r: r[0]):
        if any(tags.get(k) in v or (v == ["*"] and k in tags) for k, v in cc["lot_skip"].items()) or poly.area < cc["lot_min_m2"]:
            continue
        lo, hi = cc["occupancy"]["lot"]
        share = lo + (hi - lo) * u01("lot", lid)
        inner = poly.buffer(-cc["lot_margin_m"])
        if inner.is_empty:
            continue
        slots: list[tuple[float, float, float, float, float]] = []  # x, y, heading, length, width (stall)
        used = [aisles[i] for i in (aisle_tree.query(poly, predicate="intersects") if aisle_tree else [])]
        used = [a for a in used if a.intersection(poly).length > 10]
        if used:
            for ai, a in enumerate(used):
                seg = a.intersection(poly)
                for part in getattr(seg, "geoms", [seg]):
                    if not isinstance(part, LineString) or part.length < sw:
                        continue
                    for i in range(int(part.length // sw)):
                        s = (i + 0.5) * sw
                        c, d = part.interpolate(s), part.interpolate(min(s + 0.5, part.length))
                        t = np.array([d.x - c.x, d.y - c.y])
                        if np.linalg.norm(t) < 1e-6:
                            continue
                        t /= np.linalg.norm(t)
                        nrm = np.array([-t[1], t[0]])
                        for sg in (1, -1):
                            p = np.array([c.x, c.y]) + nrm * sg * (cc["aisle_m"] / 2 + sl / 2)
                            slots.append((p[0], p[1], heading(nrm), sl, sw))
        else:
            mrr = np.asarray(poly.minimum_rotated_rectangle.exterior.coords)[:4]
            e0, e1 = mrr[1] - mrr[0], mrr[2] - mrr[1]
            if np.linalg.norm(e0) < np.linalg.norm(e1):
                e0, e1 = e1, e0
                org = mrr[1]
            else:
                org = mrr[0]
            L, D = float(np.linalg.norm(e0)), float(np.linalg.norm(e1))
            e, f = e0 / L, e1 / D
            if f @ (mrr.mean(0) - org) < 0:
                f = -f
            if D < cc["parallel_max_m"]:
                rows = [(D / 2, "parallel")]
            elif D < cc["single_max_m"]:
                rows = [(sl / 2 + (D - sl) / 2, "perp")]
            else:
                rows, z = [], 0.0
                while z + sl <= D:
                    rows.append((z + sl / 2, "perp"))
                    if z + 2 * sl + cc["aisle_m"] <= D + 0.5:
                        rows.append((z + sl + cc["aisle_m"] + sl / 2, "perp"))
                    z += 2 * sl + cc["aisle_m"] + 0.5
            for fz, kind in rows:
                pitch, along = (cc["pitch_m"]["parallel"], heading(e)) if kind == "parallel" else (sw, heading(f))
                ln, wd = (cc["pitch_m"]["parallel"], 2.0) if kind == "parallel" else (sl, sw)
                k = int(L // pitch)
                for i in range(k):
                    p = org + e * ((L - k * pitch) / 2 + (i + 0.5) * pitch) + f * fz
                    slots.append((p[0], p[1], along, ln, wd))
        for i, (x, y, h, ln_, wd) in enumerate(slots):
            if not inner.contains(rect(x, y, h, ln_ * 0.9, wd * 0.9)):
                continue
            hh = h + (180 if u01("lot", lid, i, "flip") < 0.5 else 0)
            try_car(ctx, placed, out, ("lot", lid, i), float(x), float(y), hh, share)


# --- lamps + small 2D things ----------------------------------------------------------------


def lamps(ctx: Ctx, out: list[Obj]) -> None:
    lc = ctx.sc["lamps"]
    pts: list[np.ndarray] = []
    taken = Grid(lc["clear_m"])

    def add(p: np.ndarray, key: tuple[Any, ...]) -> None:
        pt = Point(p)
        if taken.hits(pt.buffer(lc["clear_m"] / 2)) or ctx.in_building(pt) or ctx.in_water(pt):
            return
        nd = ctx.nearest_dir(pt, ctx.sc["face_m"], ctx.near_lines(pt, ctx.sc["face_m"]))
        arm = (nd[1] - p) if nd else np.zeros(2)
        a = arm / max(float(np.linalg.norm(arm)), 1e-9)
        taken.add(pt.buffer(lc["clear_m"] / 2))
        out.append({"k": "lamp", "x": float(p[0]), "y": float(p[1]), "ax": round(float(a[0]), 3), "ay": round(float(a[1]), 3)})
        pts.append(p)

    osm = sorted((nid, xy) for nid, (t, xy) in ctx.street.nodes.items() if t.get("highway") == "street_lamp")
    for nid, xy in osm:
        add(xy, ("osm", nid))
    tree = shapely.STRtree([Point(xy) for _, xy in osm]) if osm else None
    for w, width in ctx.roads:
        if w.tags["highway"] not in lc["fallback_types"] or w.tags.get("lit") == "no":
            continue
        ln = LineString(w.xy)
        n = ln.length
        sp = lc["spacing_m"]
        for side, sign, phase in (("left", 1.0, 0.25), ("right", -1.0, 0.75)):
            for i in range(int(n // sp) + 1):
                s = (i + phase) * sp
                if s > n:
                    break
                a, b = ln.interpolate(max(s - 1, 0)), ln.interpolate(min(s + 1, n))
                t = np.array([b.x - a.x, b.y - a.y])
                t /= max(float(np.linalg.norm(t)), 1e-9)
                c = ln.interpolate(s)
                p = np.array([c.x, c.y]) + np.array([-t[1], t[0]]) * sign * (width / 2 + lc["offset_m"])
                pt = Point(p)
                if tree is not None and len(tree.query(pt.buffer(lc["osm_radius_m"]))):
                    continue
                if ctx.on_road(pt) or (ctx.rail_tree is not None and len(ctx.rail_tree.query(pt, predicate="intersects"))):
                    continue
                if ctx.junc_tree is not None and len(ctx.junc_tree.query(pt, predicate="intersects")):
                    continue
                add(p, ("fb", w.id, side, i))


def sprites(ctx: Ctx, out: list[Obj]) -> None:
    sp = ctx.sc["sprites"]
    for nid, (t, xy) in sorted(ctx.street.nodes.items(), key=lambda r: r[0]):
        kind = next((v for k in ("amenity", "barrier", "leisure", "man_made") if (v := t.get(k)) in sp), None)
        if not kind:
            continue
        d = sp[kind]
        pt = Point(xy)
        if ctx.in_building(pt) or ctx.in_water(pt) or ctx.on_road(pt):
            continue
        length = d["len_m"]
        if kind == "bicycle_parking":
            cap = parse_m(t.get("capacity")) or d["default_capacity"]
            length = min(cap / 2 * d["len_m"], d["max_m"])  # stands hold 2 bikes
        h = 0.0
        if length > 0:
            nd = ctx.nearest_dir(pt, ctx.sc["face_m"], ctx.near_lines(pt, ctx.sc["face_m"]) + [ln for ln in walk_lines(ctx, pt)])
            h = heading(nd[0]) if nd else 0.0
        out.append({"k": kind, "x": float(xy[0]), "y": float(xy[1]), "h": round(h, 1), "len": round(length, 2), "seed": nid % 100000})


def walk_lines(ctx: Ctx, pt: Point) -> list[LineString]:
    r = ctx.sc["face_m"]
    return [ctx.walk[i].exterior for i in ctx.walk_tree.query(pt.buffer(r)) if isinstance(ctx.walk[i], Polygon)]


# --- 3D: shelters, columns, parasols --------------------------------------------------------


def shelters(ctx: Ctx, out: list[Obj]) -> None:
    sh = ctx.sc["shelters"]
    cands: list[tuple[int, np.ndarray, LineString | None]] = []
    for nid, (t, xy) in ctx.street.nodes.items():
        if t.get("shelter") == "yes" or (t.get("amenity") == "shelter" and t.get("shelter_type") == "public_transport"):
            cands.append((nid, xy, None))
    for w in ctx.street.ways:
        t = w.tags
        if t.get("shelter") == "yes" or (t.get("amenity") == "shelter" and t.get("shelter_type") == "public_transport"):
            ln = LineString(w.xy)
            mid = ln.interpolate(0.5, normalized=True) if not w.closed else Polygon(w.xy).representative_point()
            cands.append((w.id, np.array([mid.x, mid.y]), ln if not w.closed else None))
    taken = Grid(sh["dedupe_m"])
    for oid, xy, ln in sorted(cands, key=lambda r: r[0]):
        pt = Point(xy)
        if taken.hits(pt.buffer(sh["dedupe_m"] / 2)) or ctx.in_building(pt) or ctx.in_water(pt):
            continue
        lines = ctx.near_lines(pt, ctx.sc["face_m"]) + [r for r in ctx.rails if r.distance(pt) < ctx.sc["face_m"]]
        nd = ctx.nearest_dir(pt, ctx.sc["face_m"], lines)
        if ln is not None and ln.length > 3:
            a, b = ln.interpolate(0.4, normalized=True), ln.interpolate(0.6, normalized=True)
            t = np.array([b.x - a.x, b.y - a.y])
            t = t / max(float(np.linalg.norm(t)), 1e-9)
        elif nd:
            t = nd[0]
        else:
            continue
        nrm = np.array([-t[1], t[0]])
        side = -1.0 if (nd and (xy - nd[1]) @ nrm < 0) else 1.0  # back wall on the side away from the road
        fp = rect(xy[0], xy[1], heading(t), sh["size_m"][0], sh["size_m"][1])
        if ctx.in_building(fp) or ctx.on_road(fp.buffer(-0.2)):
            continue
        taken.add(pt.buffer(sh["dedupe_m"] / 2))
        out.append({"k": "shelter", "x": float(xy[0]), "y": float(xy[1]), "h": round(heading(t), 1), "side": side,
                    "col": sh["roof_hex"][int(u01("sh", oid) * len(sh["roof_hex"]))]})


def columns(ctx: Ctx, out: list[Obj]) -> None:
    co = ctx.sc["columns"]
    for nid, (t, xy) in sorted(ctx.street.nodes.items(), key=lambda r: r[0]):
        if t.get("advertising") != "column":
            continue
        pt = Point(xy)
        if ctx.in_building(pt) or ctx.on_road(pt.buffer(co["radius_m"])):
            continue
        out.append({"k": "column", "x": float(xy[0]), "y": float(xy[1]), "col": co["hex"][int(u01("col", nid) * len(co["hex"]))]})


def parasol_ok(ctx: Ctx, placed: Grid, x: float, y: float, size: float) -> Polygon | None:
    fp = rect(x, y, 0, size, size)
    if ctx.in_building(fp.buffer(0.3)) or ctx.on_road(fp) or ctx.in_water(fp) or placed.hits(fp.buffer(0.3)):
        return None
    if len(ctx.trees):
        d = np.hypot(ctx.trees[:, 0] - x, ctx.trees[:, 1] - y) - ctx.trees[:, 2]
        if (d < ctx.sc["parasols"]["plazas"]["tree_clear_m"]).any():
            return None
    return fp


def parasols(ctx: Ctx, out: list[Obj]) -> None:
    pc = ctx.sc["parasols"]
    size = pc["size_m"]
    placed = Grid()
    # plaza parasols: global grid cells in a band along the plaza edge
    pz = pc["plazas"]
    named = [(t.get("name"), a) for t, a in ctx.ground.areas if t.get("name") in pz["names"]]
    named += [(w.tags.get("name"), Polygon(w.xy).buffer(0)) for w in ctx.ground.ways if w.closed and w.tags.get("name") in pz["names"]
              and (w.tags.get("place") == "square" or w.tags.get("highway") == "pedestrian")]
    cell = pz["cell_m"]
    for name, poly in named:
        b = poly.bounds
        edge = poly.boundary
        for i in range(math.floor(b[0] / cell), math.ceil(b[2] / cell)):
            for j in range(math.floor(b[1] / cell), math.ceil(b[3] / cell)):
                if u01("pz", i, j) >= pz["chance"]:
                    continue
                jx, jy = (u01("pzx", i, j) - 0.5) * 2 * pz["jitter_m"], (u01("pzy", i, j) - 0.5) * 2 * pz["jitter_m"]
                x, y = (i + 0.5) * cell + jx, (j + 0.5) * cell + jy
                pt = Point(x, y)
                if not poly.contains(pt) or not (pz["band_m"][0] <= edge.distance(pt) <= pz["band_m"][1]):
                    continue
                if any(f.distance(pt) < pz["fountain_clear_m"] for f in ctx.fountain_pts):
                    continue
                fp = parasol_ok(ctx, placed, x, y, size)
                if fp is None:
                    continue
                placed.add(fp)
                out.append({"k": "parasol", "x": x, "y": y, "h": 0.0, "col": pc["hex"][int(u01("pc", i, j) * len(pc["hex"]))]})
    # cafe parasols: outdoor_seating=yes, pushed to the nearest footway / plaza
    cf = pc["cafe"]
    venues = [(nid, t, xy) for nid, (t, xy) in ctx.street.nodes.items()]
    venues += [(w.id, w.tags, Polygon(w.xy).representative_point().coords[0] if w.closed else w.xy[0]) for w in ctx.street.ways]
    for vid, t, xy in sorted(venues, key=lambda r: r[0]):
        if t.get("outdoor_seating") != "yes" or t.get("amenity") not in cf["amenity"]:
            continue
        pt = Point(xy)
        idx = ctx.walk_tree.query(pt.buffer(cf["max_m"]))
        best, bd = None, cf["max_m"]
        for i in idx:
            g = ctx.walk[i]
            d = g.distance(pt)
            if d < bd:
                best, bd = g, d
        if best is None:
            continue
        q = nearest_points(best, pt)[0] if bd > 0 else pt
        inside = best.buffer(-size / 2 - 0.2)
        if not inside.is_empty:
            q = nearest_points(inside, q)[0]
        nd = ctx.nearest_dir(q, ctx.sc["face_m"], [g.exterior for g in [best] if isinstance(g, Polygon)])
        t_dir = nd[0] if nd else np.array([1.0, 0.0])
        n = cf["count"][0] + int(u01("cafe", vid, "n") * (cf["count"][1] - cf["count"][0] + 1))
        col = pc["hex"][int(u01("cafe", vid, "c") * len(pc["hex"]))]
        for k in range(n):
            o = (k - (n - 1) / 2) * cf["spacing_m"]
            x, y = q.x + t_dir[0] * o, q.y + t_dir[1] * o
            if not best.contains(Point(x, y)):
                continue
            fp = parasol_ok(ctx, placed, x, y, size)
            if fp is None:
                continue
            placed.add(fp)
            out.append({"k": "parasol", "x": float(x), "y": float(y), "h": round(heading(t_dir), 1), "col": col})


# --- boats ----------------------------------------------------------------------------------


def boat(bc: dict[str, Any], kind: str, key: tuple[Any, ...], x: float, y: float, h: float, length: float) -> Obj:
    k = bc[kind]
    return {"k": "boat", "kind": kind, "x": float(x), "y": float(y), "h": round(h, 1), "L": round(length, 2), "W": k["width_m"],
            "hull": k["hull_hex"][int(u01(*key, "hull") * len(k["hull_hex"]))]}


def boats(ctx: Ctx, out: list[Obj]) -> None:
    bc = ctx.sc["boats"]
    if ctx.water.is_empty:
        return
    wet = ctx.water.buffer(-bc["water_margin_m"])
    placed = Grid(20.0)
    piers = [w for w in ctx.ground.ways if w.tags.get("man_made") == "pier"]
    pier_geoms = [Polygon(w.xy).buffer(0) if w.closed else LineString(w.xy).buffer(1.0) for w in piers]
    for g in pier_geoms:
        placed.add(g)

    def fits(o: Obj) -> Polygon | None:
        fp = rect(o["x"], o["y"], o["h"], o["L"], o["W"])
        return fp if wet.contains(fp) and not placed.hits(fp) else None

    for w, g in sorted(zip(piers, pier_geoms), key=lambda r: r[0].id):
        if ctx.water.distance(g.centroid) > 20:
            continue
        mrr = np.asarray(g.minimum_rotated_rectangle.exterior.coords)[:4]
        e0, e1 = mrr[1] - mrr[0], mrr[2] - mrr[1]
        if np.linalg.norm(e0) < np.linalg.norm(e1):
            e0, e1 = e1, e0
        lp, wp = float(np.linalg.norm(e0)), float(np.linalg.norm(e1))
        e, f = e0 / lp, e1 / wp
        kind = "tour" if lp >= bc["tour"]["min_pier_m"] else "small"
        lr = bc[kind]["length_m"]
        length = lr[0] + (lr[1] - lr[0]) * u01("pier", w.id, "len")
        if kind == "tour":
            length = min(length, lp * 0.95)
        c = np.array(g.centroid.coords[0])
        sides = sorted((1, -1), key=lambda s: -ctx.water.boundary.distance(Point(c + f * s * 10)))  # open-water side first
        for s in sides:
            p = c + f * s * (wp / 2 + bc["gap_m"] + bc[kind]["width_m"] / 2)
            o = boat(bc, kind, ("pier", w.id), p[0], p[1], heading(e) + 180 * (u01("pier", w.id, "dir") < 0.5), length)
            fp = fits(o)
            if fp is not None:
                placed.add(fp)
                out.append(o)
                break
    edge = ctx.water.boundary
    for mi, mo in enumerate(bc["moorings"]):
        a, b = np.array(mo["from"], float), np.array(mo["to"], float)
        e = (b - a) / np.linalg.norm(b - a)
        total, s, k = float(np.linalg.norm(b - a)), 0.0, 0
        lr = bc[mo["kind"]]["length_m"]
        while True:
            length = lr[0] + (lr[1] - lr[0]) * u01("moor", mi, k, "len")
            if s + length > total:
                break
            c = a + e * (s + length / 2)
            q = edge.interpolate(edge.project(Point(c)))  # boat lies along the nearest bank, moves across it
            sa, sb = edge.project(q) - 5, edge.project(q) + 5
            t = np.array(edge.interpolate(sb).coords[0]) - np.array(edge.interpolate(sa).coords[0])
            t = t / max(float(np.linalg.norm(t)), 1e-9) if float(np.linalg.norm(t)) > 1 else e
            nb = np.array([-t[1], t[0]])
            o, best = None, math.inf
            for d in np.arange(-bc["snap_m"], bc["snap_m"] + 0.25, 0.5):  # the floating spot closest to the quay
                p = c + nb * d
                cand = boat(bc, mo["kind"], ("moor", mi, k), p[0], p[1], heading(t) + 180 * (u01("moor", mi, k, "dir") < 0.5), length)
                fp = fits(cand)
                if fp is not None and (dist := edge.distance(fp)) < best:
                    o, best = cand, dist
            if o:
                placed.add(rect(o["x"], o["y"], o["h"], o["L"], o["W"]))
                out.append(o)
            s += length + mo["gap_m"]
            k += 1


# --- entry ----------------------------------------------------------------------------------


_CACHE: dict[tuple[Path, Path, Path], list[Obj]] = {}


def place_all(cfg: dict[str, Any], ground_src: Path, street_src: Path, bld_src: Path, trees: np.ndarray) -> list[Obj]:
    """Every street object for the area of these cached files (computed once per process).
    trees = (n, 3) cadastre x, y, crown radius over the same area (plaza parasols keep clear)."""
    key = (ground_src, street_src, bld_src)
    if key not in _CACHE:
        _CACHE[key] = _place(cfg, ground_src, street_src, bld_src, trees)
    return _CACHE[key]


def _place(cfg: dict[str, Any], ground_src: Path, street_src: Path, bld_src: Path, trees: np.ndarray) -> list[Obj]:
    crs = cfg["crs"]
    ctx = Ctx(cfg, load_osm(ground_src, crs), load_osm(street_src, crs), load_osm(bld_src, crs), trees)
    out: list[Obj] = []
    placed = Grid()
    lot_cars(ctx, placed, out)
    street_cars(ctx, placed, out)
    lamps(ctx, out)
    sprites(ctx, out)
    shelters(ctx, out)
    columns(ctx, out)
    parasols(ctx, out)
    boats(ctx, out)
    for o in out:
        o["x"], o["y"] = round(float(o["x"]), 2), round(float(o["y"]), 2)
        if "h" in o:
            o["h"] = round(float(o["h"]), 1)
    return out


def counts(objs: list[Obj]) -> dict[str, int]:
    c: dict[str, int] = {}
    for o in objs:
        c[o["k"]] = c.get(o["k"], 0) + 1
    return dict(sorted(c.items()))
