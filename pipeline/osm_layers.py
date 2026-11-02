"""#3: OSM-derived vector layers in world coords (EPSG:25832), shared by z4_details (static, baked) and the
later viewer overlay (#9: moving cars on roads, trams on tracks, boats on water).

layers(cfg, ext) -> {name: [(geometry, props), ...]}:
  roads        carriageway centrelines (props: highway, width_m, lanes, oneway)   -> #9 cars
  tram, rail   track centrelines (props: railway, gauge_m)                         -> #9 trams / trains
  water        water areas (OSM water / riverbank polygons)                        -> #9 boats, river streaks
  bike_lanes   painted cycle-lane strips on carriageways (cycleway[:side]=lane)    -> z4_details (red strips)
  subway       U-Bahn / S-Bahn entrance points                                      -> z4_details (blue U sign)
  stops        bus / tram stop points                                               -> z4_details (stop sign)
Rules: config osm_ground (roads, skip) + z4 details (bike). Same input -> same geometry (deterministic).
CLI: osm_layers.py --district pilot -> data/layers/<district>.geojson (EPSG:25832 coordinates).
"""
from __future__ import annotations

import json
import sys
from typing import Any

import numpy as np
from shapely.geometry import LineString, Point, Polygon, mapping

from common import Bbox, base_args, load_config, path, render_frame, resolve_squares, union_bbox
from osm_ground import area_class, find_osm, load_osm, road_width, skipped

Layer = list[tuple[Any, dict[str, Any]]]


def _in(ext: Bbox, g: Any) -> bool:
    b = g.bounds
    return b[0] < ext[2] and b[2] > ext[0] and b[1] < ext[3] and b[3] > ext[1]


def lane_sides(tags: dict[str, str], lane_vals: list[str]) -> list[str]:
    """Sides ('left' / 'right') of a way with a painted cycle lane (cycleway, cycleway:both / :left / :right)."""
    sides = []
    if tags.get("cycleway") in lane_vals or tags.get("cycleway:both") in lane_vals:
        sides = ["left", "right"]
    for s in ("left", "right"):
        if tags.get(f"cycleway:{s}") in lane_vals and s not in sides:
            sides.append(s)
    return sides


def bike_strips(line: LineString, width: float, sides: list[str], bk: dict[str, Any]) -> list[Polygon]:
    """Strip polygons lane_m wide along the carriageway edge (shapely offset: + = left of the way direction)."""
    off = max(width / 2 - bk["kerb_gap_m"] - bk["lane_m"] / 2, 0.0)
    out = []
    for s in sides:
        o = line.offset_curve(off if s == "left" else -off)
        for part in getattr(o, "geoms", [o]):
            if not part.is_empty and part.length > 0:
                out.append(part.buffer(bk["lane_m"] / 2, cap_style="flat", quad_segs=2))
    return out


def layers(cfg: dict[str, Any], ext: Bbox) -> dict[str, Layer]:
    og = cfg["osm_ground"]
    bk = cfg["style"]["variants"]["Z4b"]["z4"]["details"]["bike"]
    raw = path(cfg, "raw") / "osm"
    osm = load_osm(find_osm(raw, ext), cfg["crs"])
    out: dict[str, Layer] = {k: [] for k in ("roads", "tram", "rail", "water", "bike_lanes", "subway", "stops")}
    types = og["roads"]["types"]
    for w in osm.ways:
        t = w.tags
        line = LineString(w.xy)
        if not _in(ext, line) or skipped(t, {k: v for k, v in og["skip"].items() if k != "bridge"}):
            continue
        hw, rw = t.get("highway"), t.get("railway")
        if hw in types and types[hw]["class"] in ("road", "road_minor") and t.get("area") != "yes":
            width = road_width(t, types[hw], og)
            out["roads"].append((line, {"id": w.id, "highway": hw, "width_m": width, "lanes": t.get("lanes"),
                                        "oneway": t.get("oneway", "no"), "bridge": t.get("bridge", "no")}))
            sides = lane_sides(t, bk["lane_values"])
            if sides and not t.get("bridge"):
                out["bike_lanes"] += [(g, {"id": w.id}) for g in bike_strips(line, width, sides, bk)]
        if rw in og["tracks"]:
            out["tram" if rw in ("tram", "light_rail") else "rail"].append(
                (line, {"id": w.id, "railway": rw, "gauge_m": og["tracks"][rw]["gauge_m"], "bridge": t.get("bridge", "no")}))
        if w.closed and (ac := area_class(t, og["areas"], True)) and ac[1] == "water" and t.get("amenity") != "fountain":
            poly = Polygon(w.xy).buffer(0)
            if _in(ext, poly):
                out["water"].append((poly, {"id": w.id}))
    for t, g in osm.areas:
        if (ac := area_class(t, og["areas"], False)) and ac[1] == "water" and t.get("amenity") != "fountain" and _in(ext, g):
            out["water"].append((g, {"name": t.get("name", "")}))
    try:
        det = load_osm(find_osm(raw, ext, "details"), cfg["crs"])
    except FileNotFoundError:  # older data: run 01_fetch_data.py (details query)
        det = None
    if det is not None:
        seen: list[np.ndarray] = []
        for nid, (t, xy) in sorted(det.nodes.items()):
            pt = Point(xy)
            if not _in(ext, pt):
                continue
            if t.get("railway") == "subway_entrance" or (t.get("public_transport") == "entrance" and t.get("railway") != "train_station_entrance"):
                out["subway"].append((pt, {"id": nid, "name": t.get("name", "")}))
            elif t.get("highway") == "bus_stop" or t.get("railway") == "tram_stop" or t.get("public_transport") == "platform":
                if all(np.hypot(*(xy - q)) > bk["stop_dedupe_m"] for q in seen):  # one sign per stop (platform + pole + stop)
                    seen.append(xy)
                    out["stops"].append((pt, {"id": nid, "name": t.get("name", "")}))
    return out


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    cfg = load_config()
    ext = union_bbox([render_frame(cfg, s)["ground_extent"] for s in resolve_squares(cfg, args)])
    lay = layers(cfg, ext)
    feats = [{"type": "Feature", "geometry": mapping(g), "properties": {"layer": k, **p}}
             for k, v in lay.items() for g, p in v]
    d = path(cfg, "raw").parent / "layers"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{args.district or 'tiles'}.geojson"
    f.write_text(json.dumps({"type": "FeatureCollection", "crs": {"type": "name", "properties": {"name": cfg["crs"]}},
                             "features": feats}), "utf-8")
    print(f, {k: len(v) for k, v in lay.items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
