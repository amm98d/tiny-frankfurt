"""T38: facade style class per LoD2 building, from OSM building tags + manual overrides (config facades).

Used by 02_prepare_scene.py -> data/scene/<id>/facade_styles.json ({building id: [class or style, forced]}).
Blender (render_square.facade_props) turns it into a style (config facades.styles) and AOVs for shader_style.
Matching: a LoD2 building takes the OSM outline (buffered by match_buffer_m) that holds the largest share of its
vertices (>= match_min_share). Manual overrides win: OSM names (that building, or the smallest LoD2 hull around
the named house: LoD2 often merges several houses into one block), or points (smallest building bbox around the
point; with radius_m: every building whose centre is that close). Only global data -> same in every square.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import shapely
from shapely.geometry import MultiPolygon, Polygon

from osm_ground import load_osm


def read_obj(obj: Path, origin: tuple[float, float]) -> dict[str, np.ndarray]:
    """Building id -> (n, 3) vertices in EPSG:25832 (02's OBJ is in local coords)."""
    out: dict[str, list[list[float]]] = {}
    cur: list[list[float]] = []
    with obj.open(encoding="utf-8") as f:
        for line in f:
            if line.startswith("o "):
                cur = out.setdefault(line[2:].strip(), [])
            elif line.startswith("v "):
                cur.append([float(t) for t in line.split()[1:4]])
    return {k: np.array(v) + (origin[0], origin[1], 0.0) for k, v in out.items() if v}


def matches(tags: dict[str, str], match: dict[str, list[str]]) -> bool:
    """Any key matches; value list ["*"] = any value."""
    return any(k in tags and (vals == ["*"] or tags[k] in vals) for k, vals in match.items())


def osm_outlines(src: Path, crs: str) -> list[tuple[dict[str, str], Polygon | MultiPolygon]]:
    osm = load_osm(src, crs)
    out = [(w.tags, Polygon(w.xy)) for w in osm.ways if w.closed and "building" in w.tags]
    out += [(t, a) for t, a in osm.areas if "building" in t]
    return [(t, p.buffer(0)) for t, p in out if not p.is_empty]


def assign(cfg: dict[str, Any], obj: Path, origin: tuple[float, float], src: Path) -> dict[str, list[Any]]:
    fc = cfg["facades"]
    bld = read_obj(obj, origin)
    outlines = osm_outlines(src, cfg["crs"])
    nodes = [(t, xy) for t, xy in load_osm(src, cfg["crs"]).nodes.values() if matches(t, {"amenity": ["place_of_worship"]})]
    polys = [shapely.buffer(p, fc["match_buffer_m"]) for _, p in outlines]
    tree = shapely.STRtree(polys)
    out: dict[str, list[Any]] = {}
    names: dict[str, str] = {}
    for gid, v in bld.items():
        xy = v[:, :2]
        cand = tree.query(shapely.box(*xy.min(0), *xy.max(0)))
        best, share = -1, fc["match_min_share"]
        for i in cand:
            s = float(shapely.contains_xy(polys[i], xy[:, 0], xy[:, 1]).mean())
            if s >= share:
                best, share = int(i), s
        tags = dict(outlines[best][0]) if best >= 0 else {}
        for t, p in nodes:  # worship node inside this building's outline
            if best >= 0 and shapely.contains_xy(polys[best], *p):
                tags = {**t, **tags}
        cls = next((r["class"] for r in fc["osm_rules"] if matches(tags, r["match"])), None)
        if cls:
            out[gid] = [cls, False]
        if tags.get("name"):
            names[gid] = tags["name"]
    gids = list(bld)
    hulls = [shapely.convex_hull(shapely.multipoints(bld[g][:, :2])) for g in gids]
    htree = shapely.STRtree(hulls)
    for ov in fc["overrides"]:
        want = set(ov.get("names", []))
        hit: set[str] = {g for g, n in names.items() if n in want}
        for t, p in outlines:  # LoD2 often merges several OSM houses (Römer, Neue Altstadt): smallest hull around the house
            if t.get("name") in want:
                c = p.representative_point()
                inside = [(hulls[i].area, gids[i]) for i in htree.query(c) if hulls[i].contains(c)]
                if inside:
                    hit.add(min(inside)[1])
        for x, y, *rad in ov.get("at", []):
            if rad:
                hit |= {g for g, v in bld.items() if np.hypot(*(v[:, :2].mean(0) - (x, y))) <= rad[0]}
                continue
            inside = [(float(np.prod(v[:, :2].max(0) - v[:, :2].min(0))), g) for g, v in bld.items()
                      if (v[:, :2].min(0) <= (x, y)).all() and (v[:, :2].max(0) >= (x, y)).all()]
            if inside:
                hit.add(min(inside)[1])
        for g in hit:
            out[g] = [ov["style"], True]
    return out


def write(cfg: dict[str, Any], d: Path, src: Path) -> dict[str, int]:
    meta = json.loads((d / "meta.json").read_text("utf-8"))
    styles = assign(cfg, d / "buildings.obj", tuple(meta["origin"]), src)
    (d / "facade_styles.json").write_text(json.dumps(styles, indent=0, ensure_ascii=False), "utf-8")
    counts: dict[str, int] = {}
    for c, _ in styles.values():
        counts[c] = counts.get(c, 0) + 1
    return counts
