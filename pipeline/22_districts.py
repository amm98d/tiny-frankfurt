"""#31 districts layer: Frankfurt's 46 Stadtteile as borders for the viewer -> out/tiles/<city>_districts/districts.json.

Data: OSM boundary=administrative inside Frankfurt am Main (config stadtteile.query, one cached Overpass answer in
data/raw/osm/stadtteile.json). Stadtteil = admin_level 10, or a level 9 (Ortsbezirk) with no level 10 inside (the five
one-Stadtteil Ortsbezirke, e.g. Harheim); its Ortsbezirk = the level 9 that contains it. Facts: area from the OSM
polygon (EPSG:25832), population + English label from Wikidata (P1082 with its date; cached in
data/raw/osm/stadtteile_wikidata.json). Nothing is made up: a missing fact is left out.
Projection: the anchor's mosaic px (= the city map's px, 09_life Proj at ground height), like 12_sketch --city, so the
borders cover the whole city map, drawn or not. Output: unique border pieces (shared borders once, simplified once:
neighbours meet exactly), per Stadtteil its rings (hit test + fill), name point (polygon middle, or OSM's own name point when
the middle is far from it: stadtteile.label), wash colour index (neighbours differ).
Drawn by web/districts.js. --district = the anchor (default city.anchor).
"""
from __future__ import annotations

import hashlib
import importlib
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import requests
import shapely
from pyproj import Transformer
from shapely.geometry import LineString, MultiLineString, Polygon
from shapely.ops import linemerge, polygonize, unary_union

from common import ROOT, load_config, path

life = importlib.import_module("09_life")
poi = importlib.import_module("10_poi")


def overpass(cfg: dict[str, Any], query: str, cache: Path, force: bool) -> dict[str, Any]:
    """Cached Overpass answer (mirrors in order, rounds with a pause: servers are often busy)."""
    if cache.exists() and not force:
        return json.loads(cache.read_text("utf-8"))
    oc, sc = cfg["osm"], cfg["stadtteile"]
    for rnd in range(sc["retries"]):
        for url in oc["overpass_urls"]:
            try:
                r = requests.post(url, data={"data": query}, headers={"User-Agent": oc["user_agent"]}, timeout=sc["timeout_s"])
                r.raise_for_status()
                data = r.json()
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
                print(f"  {cache.name}: {len(data['elements'])} elements")
                return data
            except (requests.RequestException, ValueError) as e:
                print(f"  {url}: {e}")
        time.sleep(sc["retry_wait_s"])
    raise SystemExit("overpass: no answer")


def wikidata(cfg: dict[str, Any], qids: list[str], cache: Path) -> dict[str, dict[str, Any]]:
    """Qid -> {pop, pop_date, en, enwiki, dewiki}; one request per 50 ids, cached."""
    out: dict[str, dict[str, Any]] = json.loads(cache.read_text("utf-8")) if cache.exists() else {}
    todo = [q for q in dict.fromkeys(qids) if "dewiki" not in out.get(q, {}) and re.fullmatch(r"Q\d+", q)]   # old entries: no titles
    for i in range(0, len(todo), 50):
        try:
            r = requests.get(cfg["poi"]["wikidata_api"], params={"action": "wbgetentities", "ids": "|".join(todo[i:i + 50]),
                             "props": "labels|claims|sitelinks", "languages": "en|de", "sitefilter": "enwiki|dewiki", "format": "json"},
                             headers={"User-Agent": cfg["osm"]["user_agent"]}, timeout=60)
            r.raise_for_status()
        except requests.RequestException as e:
            print(f"  wikidata: {e} (no facts for {len(todo) - i} ids)")
            break
        for q, ent in r.json().get("entities", {}).items():
            best = None   # population: preferred rank first, then the newest point in time (P585)
            for c in ent.get("claims", {}).get("P1082", []):
                try:
                    v = int(float(c["mainsnak"]["datavalue"]["value"]["amount"]))
                except (KeyError, ValueError, TypeError):
                    continue
                d = ""
                for qq in c.get("qualifiers", {}).get("P585", []):
                    d = qq.get("datavalue", {}).get("value", {}).get("time", "")
                key = (c.get("rank") == "preferred", d)
                if c.get("rank") != "deprecated" and (best is None or key > best[0]):
                    best = (key, v, d)
            sl = ent.get("sitelinks", {})
            out[q] = {"pop": best[1] if best else None, "pop_date": best[2][1:11] if best and best[2] else "",
                      "en": ent.get("labels", {}).get("en", {}).get("value", ""),
                      "enwiki": sl.get("enwiki", {}).get("title", ""), "dewiki": sl.get("dewiki", {}).get("title", "")}
    if todo:
        cache.write_text(json.dumps(out, ensure_ascii=False, indent=0), "utf-8")
    return out


def polygon_of(rel: dict[str, Any], tr: Transformer) -> Any:
    """Relation (out geom) -> (multi)polygon in metres: outer rings minus inner rings."""
    parts: dict[str, list[LineString]] = {"outer": [], "inner": []}
    for m in rel.get("members", []):
        g = m.get("geometry")
        if m["type"] != "way" or not g:
            continue
        x, y = tr.transform([p["lon"] for p in g], [p["lat"] for p in g])
        parts["inner" if m.get("role") == "inner" else "outer"].append(LineString(np.c_[x, y]))
    outer = unary_union(list(polygonize(parts["outer"])))
    if parts["inner"]:
        outer = outer.difference(unary_union(list(polygonize(parts["inner"]))))
    return shapely.make_valid(outer)


def en_name(de: str, osm_en: str | None, wd_en: str) -> str:
    """English name only where it really differs (OSM name:en, else the Wikidata label without 'Frankfurt-')."""
    cand = osm_en or re.sub(r"\s*\(.*\)$", "", re.sub(r"^Frankfurt[- ](am Main[- ])?", "", wd_en or ""))
    norm = lambda s: re.sub(r"[^a-zäöüß]", "", s.lower())
    return cand if cand and norm(cand) != norm(de) else ""


def label_point(cfg: dict[str, Any], rel: dict[str, Any], poly: Any, places: list[dict[str, Any]], tr: Transformer) -> tuple[Any, str]:
    """Name point (cfg crs) + where it came from: the polygon's middle (polylabel), or OSM's own name point (member role
    stadtteile.label.roles, else a same-name place node inside) when the middle is more than label.snap_m from it."""
    lc = cfg["stadtteile"]["label"]
    mid = shapely.ops.polylabel(max(getattr(poly, "geoms", [poly]), key=lambda g: g.area), tolerance=10)
    cands = [(f"{r} n{m['ref']}", m) for r in lc["roles"] for m in rel.get("members", [])
             if m["type"] == "node" and m.get("role") == r and "lat" in m]
    cands += [(f"place n{n['id']}", n) for n in places if n["tags"].get("name") == rel["tags"]["name"]]
    for src, n in cands:
        pt = shapely.Point(*tr.transform(n["lon"], n["lat"]))
        if poly.contains(pt):
            return (pt, src) if pt.distance(mid) > lc["snap_m"] else (mid, "middle")
    return mid, "middle"


def colour_graph(polys: list[Any], n: int, touch_m: float) -> list[int]:
    """Greedy colouring, biggest first: neighbours (sharing a border) get different wash colours."""
    order = sorted(range(len(polys)), key=lambda i: -polys[i].area)
    grown = [p.buffer(touch_m) for p in polys]
    col = [-1] * len(polys)
    for i in order:
        used = {col[j] for j in range(len(polys)) if col[j] >= 0 and grown[i].intersects(polys[j])}
        col[i] = next((c for c in range(n) if c not in used), 0)
    return col


def flat(pts: np.ndarray) -> list[int]:
    """Map px -> [x0, y0, dx1, dy1, ...] (whole px, deltas: small JSON)."""
    q = np.round(pts).astype(np.int64)
    d = np.vstack([q[:1], np.diff(q, axis=0)])
    keep = np.r_[True, np.any(d[1:] != 0, axis=1)]   # drop repeated px
    q = q[keep]
    d = np.vstack([q[:1], np.diff(q, axis=0)])
    return [int(v) for v in d.ravel()]


def stadtteile(cfg: dict[str, Any], osm: dict[str, Any]) -> tuple[list[Any], list[Any], list[Any], Any]:
    """(Stadtteile, Ortsbezirke (level 9), level 10, city polygon) from the cached Overpass answer, all as (relation,
    polygon in cfg crs). Stadtteil = level 10, or a level 9 with no level 10 inside; only relations inside the city."""
    sc = cfg["stadtteile"]
    tr = Transformer.from_crs("EPSG:4326", cfg["crs"], always_xy=True)
    rels = [e for e in osm["elements"] if e["type"] == "relation"]
    city = next((e for e in rels if e["tags"].get("admin_level") in ("6", "8") and e["tags"].get("name") == sc["city_name"]), None)
    l9 = [(e, polygon_of(e, tr)) for e in rels if e["tags"].get("admin_level") == "9"]
    l10 = [(e, polygon_of(e, tr)) for e in rels if e["tags"].get("admin_level") == "10"]
    cpoly = polygon_of(city, tr) if city else unary_union([p for _, p in l9 + l10])
    inner = cpoly.buffer(-sc["inside_m"])
    l10 = [(e, p) for e, p in l10 if inner.contains(p.representative_point())]
    l9 = [(e, p) for e, p in l9 if inner.contains(p.representative_point())]
    st = l10 + [(e, p) for e, p in l9 if not any(p.contains(q.representative_point()) for _, q in l10)]
    return st, l9, l10, cpoly


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--district", help="anchor district (its mosaic px = map px); default city.anchor")
    g.add_argument("--tiles", help="(unused: the layer is city-wide) accepted for the standard CLI")
    ap.add_argument("--force", action="store_true", help="fetch OSM + Wikidata again and rewrite")
    args = ap.parse_args()
    cfg = load_config()
    sc = cfg["stadtteile"]
    anchor = args.district or cfg["city"]["anchor"]
    crop = poi.mosaic_crop(cfg, anchor)
    if not crop:
        print(f"need {anchor} mosaics with one common crop (05_stitch.py)")
        return 1
    aorg = crop[0]
    raw = path(cfg, "raw") / "osm"
    osm_p, wd_p = raw / "stadtteile.json", raw / "stadtteile_wikidata.json"
    out_dir = path(cfg, "tiles") / f"{cfg['city']['name']}_districts"   # own R2 folder (deploy.city_wide_data)
    out_json = out_dir / "districts.json"
    key = hashlib.sha1(json.dumps([sc, aorg], sort_keys=True).encode()).hexdigest()[:12]
    if out_json.exists() and not args.force and osm_p.exists() and out_json.stat().st_mtime > max(osm_p.stat().st_mtime, Path(__file__).stat().st_mtime) \
            and json.loads(out_json.read_text("utf-8")).get("key") == key:
        print(f"skip {out_json} (up to date)")
        return 0
    osm = overpass(cfg, sc["query"], osm_p, args.force)
    st, l9, l10, cpoly = stadtteile(cfg, osm)
    print(f"{len(st)} Stadtteile ({len(l10)} level 10 + {len(st) - len(l10)} level 9 without parts), {len(l9)} Ortsbezirke")
    if len(st) != sc["expect"]:
        print(f"  warning: expected {sc['expect']} Stadtteile")
    wd = wikidata(cfg, [e["tags"].get("wikidata", "") for e, _ in st], wd_p)
    pr = life.Proj(cfg, aorg)
    P = lambda xy: pr.img(np.asarray(xy, float), 0.0)
    tol = sc["simplify_m"]
    # unique border pieces: every boundary once (shared ways meet exactly), merged, simplified once
    bnd = unary_union([p.boundary for _, p in st] + [cpoly.boundary])
    merged = linemerge(bnd) if not isinstance(bnd, LineString) else bnd
    pieces = list(merged.geoms) if isinstance(merged, MultiLineString) else [merged]
    outer_b = cpoly.boundary.buffer(1.0)
    edges = []
    for ln in pieces:
        s = ln.simplify(tol)
        if s.length < tol:
            continue
        edges.append({"p": flat(P(np.asarray(s.coords)[:, :2])), "o": int(outer_b.contains(ln.interpolate(0.5, normalized=True)))})
    cols = colour_graph([p for _, p in st], len(sc["ui"]["wash"]), sc["touch_m"])
    places = [n for n in osm["elements"] if n["type"] == "node" and "place" in n.get("tags", {})]
    if not places:
        print("  no place nodes in the cached answer (older query): --force fetches them")
    trw = Transformer.from_crs("EPSG:4326", cfg["crs"], always_xy=True)
    ds = []
    for (e, p), c in zip(st, cols):
        t = e["tags"]
        ob = next((o for o, q in l9 if q.contains(p.representative_point())), None)
        w = wd.get(t.get("wikidata", ""), {})
        lab, lsrc = label_point(cfg, e, p, places, trw)
        if lsrc != "middle":
            print(f"  {t['name']}: name at OSM {lsrc}")
        rings = []
        for g in getattr(p, "geoms", [p]):
            for r in [g.exterior, *g.interiors]:
                s = np.asarray(r.simplify(tol).coords)[:, :2]
                if len(s) >= 4:
                    rings.append(flat(P(s)))
        x0, y0 = P([[p.bounds[0], p.bounds[3]]])[0]
        d = {"n": t["name"], "c": [round(v) for v in P([[lab.x, lab.y]])[0]], "w": c, "r": rings,
             "km2": round(p.area / 1e6, 2), "osm": e["id"]}
        if (en := en_name(t["name"], t.get("name:en"), w.get("en", ""))):
            d["en"] = en
        if ob is not None:
            d["ob"] = ob["tags"]["name"]
        elif t["name"] in sc.get("ob_missing", {}):   # Ortsbezirk whose relation is gone from OSM
            d["ob"] = sc["ob_missing"][t["name"]]
        if t.get("wikidata"):
            d["wd"] = t["wikidata"]
        if w.get("pop") and w.get("pop_date"):   # only a dated count (undated Wikidata values can be decades old)
            d["pop"], d["pop_date"] = w["pop"], w.get("pop_date", "")
        if w.get("enwiki"):
            d["enwiki"] = w["enwiki"]
        if w.get("dewiki"):
            d["dewiki"] = w["dewiki"]
        ds.append(d)
    ds.sort(key=lambda d: -d["km2"])
    out = {"key": key, "origin_px": aorg, "ui": {**sc["ui"], "font": cfg["ui"]["fonts"]["label"], "font_caps": cfg["ui"]["fonts"]["district"]}, "edges": edges, "districts": ds,
           "src": {"borders": "© OpenStreetMap contributors (ODbL)", "facts": "Wikidata (CC0)"}}
    out_dir.mkdir(parents=True, exist_ok=True)
    txt = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    out_json.unlink(missing_ok=True)   # may be hard-linked into a built site: never write through the link
    out_json.write_text(txt, "utf-8")
    nv = sum(len(e["p"]) for e in edges) // 2
    print(f"wrote {out_json.relative_to(ROOT) if out_json.is_relative_to(ROOT) else out_json}: {len(ds)} Stadtteile, {len(edges)} border pieces "
          f"({nv} points), {len(txt) / 1024:.0f} KB; pop for {sum('pop' in d for d in ds)}, English name for {sum('en' in d for d in ds)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
