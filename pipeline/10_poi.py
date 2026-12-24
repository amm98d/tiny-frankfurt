"""Map labels (#2): landmarks + city quarters for the viewer -> out/tiles/<district>_ui/poi.json.

Data: one cached Overpass query (config poi.query, file prefix "poi", same area as 01_fetch_data) + the curated
must-have list (config poi.curated: rank order, short English text, Wikipedia titles). OSM sights with a wikidata tag
that are not curated are added after them, text from Wikidata (cached in data/raw/osm/wikidata.json) unless config
poi.texts has a hand-written one for that QID. Every label carries the English (w) and German (wd) Wikipedia title.
Positions in MOSAIC px with 09_life's projection (same crop as 05_stitch, so they fit every style). Buildings are
anchored at their visible top: the highest z where the depth (Google / render EXR) agrees with the footprint lifted
to z; that also proves the building is really drawn on this map (else no label). Bridges sit on their deck height,
quarters (OSM admin_level 10) at the label point of their visible ground. Text + sizes for the viewer: config ui.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import re
import sys
from pathlib import Path
from typing import Any

import numpy as np
import requests
import shapely
from pyproj import Transformer
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import linemerge, polygonize, polylabel, unary_union

from common import ROOT, base_args, district_mosaic_metas, load_config, path, render_frame, resolve_squares, union_bbox, planned_crop, district_squares

life = importlib.import_module("09_life")
fetch = importlib.import_module("01_fetch_data")


def mosaic_crop(cfg: dict[str, Any], district: str) -> tuple[list[int], list[int]] | None:
    """origin_px + size_px shared by all <district>_* mosaics (05_stitch)."""
    crops = {(tuple(j["origin_px"]), tuple(j["size_px"])) for j in district_mosaic_metas(cfg, district)}
    if not crops and district in cfg["districts"]:   # #24: no mosaic yet -> the crop 05_stitch will use
        pc = planned_crop(cfg, district_squares(cfg, district))
        if pc:
            print(f"{district}: no mosaic yet, crop from the render windows {pc}")
        return pc
    if len(crops) > 1:   # a stray test mosaic (e.g. <d>_strip_Z4b) with its own crop: the merged style's crop wins
        own = path(cfg, "mosaic") / f"{district}_{cfg['city']['style']}.json"
        if own.exists():
            j = json.loads(own.read_text("utf-8"))
            crops = {(tuple(j["origin_px"]), tuple(j["size_px"]))}
    if len(crops) != 1:
        return None
    (o, s), = crops
    return list(o), list(s)


def load_elements(src: Path, crs: str, seen: set[tuple[str, Any]] | None = None, ways: set[int] | None = None) -> list[dict[str, Any]]:
    """Overpass JSON -> [{tags, type, geom}] in EPSG:25832 (nodes = Point, closed ways = Polygon, relations = area)."""
    tr = Transformer.from_crs("EPSG:4326", crs, always_xy=True)

    def xy(g: list[dict[str, float] | None]) -> np.ndarray:
        g = [p for p in g if p]
        x, y = tr.transform([p["lon"] for p in g], [p["lat"] for p in g])
        return np.c_[x, y]

    out = []
    for e in json.loads(src.read_text("utf-8"))["elements"]:
        if ways is not None and not (e["type"] == "way" and e.get("id") in ways):   # #33 only these OSM ways
            continue
        if seen is not None:   # #24 city sketch: chunked queries overlap -> each OSM element once
            if (e["type"], e.get("id")) in seen:
                continue
            seen.add((e["type"], e.get("id")))
        tags = e.get("tags", {})
        geom = None
        if e["type"] == "node":
            geom = Point(tr.transform(e["lon"], e["lat"]))
        elif e["type"] == "way" and len(e.get("geometry") or []) >= 2:
            p = xy(e["geometry"])
            closed = len(p) > 3 and np.allclose(p[0], p[-1])
            area = closed and (tags.get("area") == "yes" or not ({"highway", "bridge"} & tags.keys()))
            geom = Polygon(p) if area else LineString(p)
        elif e["type"] == "relation":
            rings: dict[str, list[LineString]] = {"outer": [], "inner": []}
            for m in e.get("members", []):
                if m["type"] == "way" and len(m.get("geometry") or []) >= 2:
                    rings["inner" if m.get("role") == "inner" else "outer"].append(LineString(xy(m["geometry"])))
            if rings["outer"]:
                g = unary_union(list(polygonize(linemerge(rings["outer"]))))
                if rings["inner"]:
                    g = g.difference(unary_union(list(polygonize(linemerge(rings["inner"])))))
                geom = g if not g.is_empty else None
        if geom is not None and not geom.is_empty:
            if not geom.is_valid:
                geom = geom.buffer(0)
            out.append({"tags": tags, "type": e["type"], "id": e.get("id"), "geom": geom})
    return out


class Anchor:
    """World geometry -> label anchor in mosaic px (top of what is really drawn), or None."""

    def __init__(self, cfg: dict[str, Any], pr: Any, hm: np.ndarray, buildings: list[Any]) -> None:
        self.pc, self.pr, self.hm = cfg["poi"], pr, hm
        self.H, self.W = hm.shape
        self.bld = buildings
        self.tree = shapely.STRtree(buildings) if buildings else None

    def inside(self, p: np.ndarray, e: float | None = None) -> bool:
        e = self.pc["edge_px"] if e is None else e
        return e <= p[0] <= self.W - e and e <= p[1] <= self.H - e

    def drawn(self, p: np.ndarray) -> bool:
        return bool(np.isfinite(life.lookup(self.hm, p[None])[0]))

    def samples(self, poly: Any) -> np.ndarray:
        x0, y0, x1, y1 = poly.bounds
        step = max(self.pc["sample_m"], ((x1 - x0) * (y1 - y0) / 6000) ** 0.5)  # cap ~6000 samples
        gx, gy = np.meshgrid(np.arange(x0 + step / 2, x1, step), np.arange(y0 + step / 2, y1, step))
        pts = np.c_[gx.ravel(), gy.ravel()]
        pts = pts[shapely.contains_xy(poly, pts[:, 0], pts[:, 1])] if len(pts) else pts
        if len(pts) < self.pc["min_hits"]:
            c = poly.representative_point()
            pts = np.array([[c.x, c.y]])
        return pts

    def roof(self, poly: Any, z_max: float) -> tuple[np.ndarray, float] | None:
        """Highest z where the depth agrees with the footprint lifted to z -> (top-centre px, z)."""
        pc = self.pc
        pts = self.samples(poly)
        p0 = self.pr.img(pts, 0.0)
        zs = np.arange(z_max, -0.01, -pc["z_step_m"])
        ix = np.floor(p0[:, 0]).astype(int)[None].repeat(len(zs), 0)
        iy = np.floor(p0[None, :, 1] + self.pr.uz * zs[:, None]).astype(int)  # (Z, N)
        ok = (ix >= 0) & (ix < self.W) & (iy >= 0) & (iy < self.H)
        h = np.where(ok, self.hm[np.clip(iy, 0, self.H - 1), np.clip(ix, 0, self.W - 1)], np.nan)
        hit = np.abs(h - zs[:, None]) < pc["z_tol_m"]
        need = min(len(pts), max(pc["min_hits"], int(pc["min_hit_share"] * len(pts))))
        good = hit.sum(1) >= need
        if not good.any():
            return None
        top = int(np.argmax(good))
        z = float(zs[top])
        sel = p0[hit[top]]
        return np.array([sel[:, 0].mean(), sel[:, 1].min() + self.pr.uz * z]), z

    def deck(self, pts: np.ndarray, mid: Any) -> tuple[np.ndarray, float] | None:
        lo, hi = self.pc["bridge_z"]
        z, _ = life.surface_z(self.pr, self.hm, pts, np.arange(lo, hi, 0.5))
        p = self.pr.img(np.array([[mid.x, mid.y]]), z)[0]
        return (p, z) if self.inside(p) and self.drawn(p) else None

    def building_at(self, pt: Any) -> Any:
        if self.tree is None:
            return None
        hits = [self.bld[i] for i in self.tree.query(pt.buffer(3))]
        return min(hits, key=lambda g: g.distance(pt) * 1e6 + g.area) if hits else None

    def of(self, geom: Any, tags: dict[str, str], at: list[float] | None = None) -> tuple[np.ndarray, float] | None:
        pc = self.pc
        if at:
            z = at[2] if len(at) > 2 else 0.0
            p = self.pr.img(np.array([at[:2]], float), z)[0]
            return (p, z) if self.inside(p, 0) else None   # #33 a fixed spot (tower top) may sit near this area's edge
        try:
            z_max = min(pc["z_max_m"], float(tags["height"].split()[0]) * 1.15 + 5)  # OSM height (with antenna slack) caps the search
        except (KeyError, ValueError):
            z_max = pc["z_max_m"]
        if geom.geom_type == "LineString":  # bridge: midpoint on the deck
            pts = np.array([geom.interpolate(f, normalized=True).coords[0] for f in np.linspace(0.1, 0.9, 17)])
            return self.deck(pts, geom.interpolate(0.5, normalized=True))
        if geom.geom_type in ("Polygon", "MultiPolygon") and tags.get("man_made") == "bridge":
            return self.deck(self.samples(geom), geom.representative_point())
        if geom.geom_type == "Point":  # a node inside a building = that building
            b = self.building_at(geom)
            if b is not None:
                geom, tags = b, {**tags, "building": "yes"}
        if geom.geom_type in ("Polygon", "MultiPolygon") and geom.area < 60000 and (
                "building" in tags or tags.get("amenity") == "place_of_worship" or "tourism" in tags or "historic" in tags):
            r = self.roof(geom, z_max)
            if r is None or (r[1] < pc["min_drawn_m"] and "building" in tags):
                return None
            return r if self.inside(r[0]) else None
        c = geom.representative_point() if geom.geom_type != "Point" else geom
        p = self.pr.img(np.array([[c.x, c.y]]), 0.0)[0]
        return (p, 0.0) if self.inside(p) and self.drawn(p) else None


def geom_order(e: dict[str, Any]) -> int:
    """Best element for a name: building polygon > other polygon > bridge line > node."""
    g, t = e["geom"], e["tags"]
    if g.geom_type in ("Polygon", "MultiPolygon"):
        return 0 if "building" in t else 1
    return 2 if g.geom_type == "LineString" else 3


def wikidata(cfg: dict[str, Any], qids: list[str]) -> dict[str, dict[str, str]]:
    """Qid -> {desc, wiki, dewiki} (English description, en + de Wikipedia titles), cached in data/raw/osm/wikidata.json;
    one request per 50 ids. Cache entries from before dewiki was stored are fetched again."""
    cache_p = path(cfg, "raw") / "osm" / "wikidata.json"
    cache: dict[str, dict[str, str]] = json.loads(cache_p.read_text("utf-8")) if cache_p.exists() else {}
    todo = [q for q in dict.fromkeys(qids) if "dewiki" not in cache.get(q, {}) and re.fullmatch(r"Q\d+", q)]
    for i in range(0, len(todo), 50):
        try:
            r = requests.get(cfg["poi"]["wikidata_api"], params={"action": "wbgetentities", "ids": "|".join(todo[i:i + 50]),
                             "props": "descriptions|sitelinks", "languages": "en", "sitefilter": "enwiki|dewiki", "format": "json"},
                             headers={"User-Agent": cfg["osm"]["user_agent"]}, timeout=60)
            r.raise_for_status()
        except requests.RequestException as e:
            print(f"  wikidata: {e} (no descriptions for {len(todo) - i} ids)")
            break
        for q, ent in r.json().get("entities", {}).items():
            cache[q] = {"desc": ent.get("descriptions", {}).get("en", {}).get("value", ""),
                        "wiki": ent.get("sitelinks", {}).get("enwiki", {}).get("title", ""),
                        "dewiki": ent.get("sitelinks", {}).get("dewiki", {}).get("title", "")}
    if todo:
        cache_p.write_text(json.dumps(cache, ensure_ascii=False, indent=0), "utf-8")
    return cache


def extra_quarters(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """#37 config poi.extra_quarters (OSM relation ids): quarter labels for areas outside Frankfurt (no admin_level 10
    there). One cached Overpass answer data/raw/osm/quarters_extra.json (fetched again when the id list changes)."""
    ids = cfg["poi"].get("extra_quarters") or []
    if not ids:
        return []
    dst = path(cfg, "raw") / "osm" / "quarters_extra.json"
    have = json.loads(dst.read_text("utf-8")) if dst.exists() else None
    if not have or sorted(e["id"] for e in have["elements"] if e["type"] == "relation") != sorted(ids):
        oc = cfg["osm"]
        q = f"[out:json][timeout:120];rel(id:{','.join(str(i) for i in ids)});out body geom;"
        for i, url in enumerate(oc["overpass_urls"]):
            try:
                r = requests.post(url, data={"data": q}, headers={"User-Agent": oc["user_agent"]}, timeout=oc["timeout_s"])
                r.raise_for_status()
                if not r.json()["elements"]:
                    raise requests.RequestException("empty answer")
                break
            except (requests.RequestException, ValueError) as e:
                print(f"  {url}: {str(e)[:200]}")
                if i == len(oc["overpass_urls"]) - 1:
                    raise
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(r.content)
    return load_elements(dst, cfg["crs"])


def quarter_labels(cfg: dict[str, Any], district: str, pr: Any, size: list[int], els: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """City quarters (OSM admin_level 10, k "d"): one label at the label point of the quarter's visible ground when it
    covers poi.district_min_share of this map, or (#30, Stadtteile not in poi.district_own_skip) when at least
    poi.district_own_share of the quarter itself is on this map (quarters split between two areas were dropped by both)."""
    pc = cfg["poi"]
    W, H = size
    view = Polygon(pr.world(np.array([[0, 0], [W, 0], [W, H], [0, H]], float)))
    quarters: dict[str, Any] = {}
    for e in els:
        t = e["tags"]
        if t.get("boundary") == "administrative" and t.get("admin_level") in pc["district_levels"] and t.get("name"):
            shown = pc["district_names"].get(t["name"], t["name"])
            if shown:
                quarters[shown] = unary_union([quarters[shown], e["geom"]]) if shown in quarters else e["geom"]
    for e in extra_quarters(cfg):   # #37: named places outside Frankfurt (Ober-Eschbach = Bad Homburg admin_level 9)
        if e["type"] == "relation" and e["tags"].get("name"):
            n = e["tags"]["name"]
            quarters[n] = unary_union([quarters[n], e["geom"]]) if n in quarters else e["geom"]
    keep = {n for n, g in quarters.items() if (v := g.intersection(view)).area / view.area >= pc["district_min_share"]}
    st_f = path(cfg, "raw") / "osm" / "stadtteile.json"
    if st_f.exists():
        # official Stadtteile (22_districts: level 10 + the five one-Stadtteil level 9 Ortsbezirke, inside Frankfurt only)
        dmod = importlib.import_module("22_districts")
        for e, g in dmod.stadtteile(cfg, json.loads(st_f.read_text("utf-8")))[0]:
            shown = pc["district_names"].get(e["tags"]["name"], e["tags"]["name"])
            if shown and shown not in pc.get("district_own_skip", []) and g.intersection(view).area / g.area >= pc["district_own_share"]:
                quarters[shown] = unary_union([quarters[shown], g]) if shown in quarters else g
                keep.add(shown)
    out = []
    for name, g in sorted(quarters.items()):
        vis = g.intersection(view)
        if vis.is_empty or name not in keep:
            continue
        part = max(getattr(vis, "geoms", [vis]), key=lambda q: q.area)
        c = polylabel(part, tolerance=5)
        p = pr.img(np.array([[c.x, c.y]]), 0.0)[0]
        out.append({"n": name, "k": "d", "x": round(float(p[0]), 1), "y": round(float(p[1]), 1), "z": 0, "d": "", "w": "", "q": ""})
    return out


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--quarters-only", action="store_true", help="#30: refresh only the quarter (district name) labels of an existing poi.json")
    args = ap.parse_args()
    if not args.district:
        print("10_poi needs --district (labels are per district mosaic)")
        return 1
    cfg = load_config()
    pc = cfg["poi"]
    squares = resolve_squares(cfg, args)
    crop = mosaic_crop(cfg, args.district)
    if not crop:
        print(f"need {args.district} mosaics with one common crop (05_stitch.py)")
        return 1
    origin, size = crop
    out_dir = path(cfg, "tiles") / f"{args.district}_ui"
    out_json = out_dir / "poi.json"
    # fetch (cached): same area as 01_fetch_data
    area = union_bbox([render_frame(cfg, s)["ground_extent"] for s in squares])
    fcfg = {**cfg, "osm": {**cfg["osm"], "poi_query": pc["query"]}}
    with requests.Session() as session:
        fetch.fetch_osm(session, fcfg, area, False, "poi_query", "poi")
    from osm_ground import find_osm
    src = find_osm(path(cfg, "raw") / "osm", area, "poi")
    key = hashlib.sha1(json.dumps([pc, cfg["ui"], origin, size, src.name], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    depth = [p for s in squares for p in (ROOT / "out" / "google" / f"{s}_depth.exr", path(cfg, "render") / f"{s}.exr") if p.exists()]
    newest = max(p.stat().st_mtime for p in [src, *depth, Path(__file__)])
    if not args.quarters_only and out_json.exists() and not args.force and out_json.stat().st_mtime > newest and json.loads(out_json.read_text("utf-8")).get("key") == key:
        print(f"skip {out_json} (up to date)")
        return 0
    pr = life.Proj(cfg, origin)
    if args.quarters_only:   # #30: refresh only the quarter names of an existing poi.json (landmarks + texts kept)
        data = json.loads(out_json.read_text("utf-8"))
        q = quarter_labels(cfg, args.district, pr, size, load_elements(src, cfg["crs"]))
        data["labels"] = [l for l in data["labels"] if l["k"] != "d"] + q
        for i, l in enumerate(data["labels"]):
            l["r"] = i + 1
        out_json.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), "utf-8")
        print(f"{args.district}: quarters {', '.join(l['n'] for l in q)} -> {out_json}")
        return 0
    hm, used = life.height_map(cfg, squares, origin, size)
    print(f"{args.district}: mosaic {size[0]}x{size[1]} px, heights from {len(used)} depth files, OSM {src.name}")
    els = load_elements(src, cfg["crs"])
    bsrc = find_osm(path(cfg, "raw") / "osm", area, "buildings")
    bels = load_elements(bsrc, cfg["crs"])
    blds = [e["geom"] for e in bels if "building" in e["tags"] and e["geom"].geom_type in ("Polygon", "MultiPolygon")]
    ways = {e["id"]: e for e in bels if e["type"] == "way"}   # #33 curated `way`: a building by OSM way id
    ground_read = [False]

    def way_el(wid: int) -> dict[str, Any] | None:
        """#33: OSM way by id from the buildings data, else from the ground data (stadium, ...); None = not in this area."""
        if wid not in ways and not ground_read[0]:
            ground_read[0] = True
            try:
                gels = load_elements(find_osm(path(cfg, "raw") / "osm", area, "osm"), cfg["crs"], ways={c["way"] for c in pc["curated"] if c.get("way")})
            except FileNotFoundError:
                gels = []
            ways.update({e["id"]: e for e in gels if e["type"] == "way" and e["id"] not in ways})
        return ways.get(wid)
    anc = Anchor(cfg, pr, hm, blds)
    by_name: dict[str, list[dict[str, Any]]] = {}
    for e in els:
        n = e["tags"].get("name")
        if n and e["tags"].get("boundary") != "administrative":
            by_name.setdefault(n, []).append(e)
    labels: list[dict[str, Any]] = []
    used_names: set[str] = set()

    def place(name: str, cands: list[dict[str, Any]], at: list[float] | None = None) -> tuple[np.ndarray, float, dict[str, str]] | None:
        if not cands and at:   # #30: tower sprite without an OSM poi entry -> its configured top
            r = anc.of(None, {}, at)
            return (r[0], r[1], {}) if r else None
        for e in sorted(cands, key=geom_order):
            r = anc.of(e["geom"], e["tags"], at)
            if r:
                return r[0], r[1], e["tags"]
        return None

    # curated must-haves (rank order)
    for c in pc["curated"]:
        if c.get("way"):   # #33: placed on this OSM way (no poi entry, or the name is not the label)
            e = way_el(c["way"])
            names, cands = [], [e] if e else []
        else:
            rx = re.compile(c["match"])
            names = [n for n in by_name if rx.search(n)]
            cands = [e for n in names for e in by_name[n]]
        if not cands and not c.get("at"):
            continue
        r = place(c.get("match", c.get("label", "")), cands, c.get("at"))
        if not r:
            continue
        p, z, tags = r
        labels.append({"n": c.get("label") or tags.get("name", c.get("match", "")), "k": "l", "x": round(float(p[0]), 1), "y": round(float(p[1]), 1),
                       "z": round(z), "d": c.get("desc", ""), "w": c.get("wiki", ""), "wd": c.get("wiki_de", ""),
                       "q": c.get("q") or tags.get("wikidata", ""), "c": 1})   # c = curated (#11 dice); q: config wins (sprite-only towers)
        used_names.update(names)
    n_cur = len(labels)
    # OSM extras with a wikidata tag
    ex = pc["extras"]
    texts = pc.get("texts") or {}
    cur_q = {l["q"] for l in labels if l["q"]}   # a curated sight again under another OSM name (Friedenskirche = Friedenskirche Harheim)
    extra = []
    for n, cands in by_name.items():
        if n in used_names or any(n == l["n"] for l in labels):
            continue
        tagged = [e for e in cands if e["tags"].get("wikidata") and e["tags"]["wikidata"] not in cur_q
                  and not any(e["tags"].get(k) in v for k, v in (ex.get("skip_tags") or {}).items())
                  and (any(e["tags"].get(k) in v for k, v in ex["tags"].items()) or "building" in e["tags"])]
        if not tagged:
            continue
        r = place(n, tagged)
        if not r:
            continue
        p, z, tags = r
        tagish = any(tags.get(k) in v for k, v in ex["tags"].items())
        if not tagish and z < ex["min_height_m"]:
            continue
        score = z + (60 if tags.get("tourism") in ("attraction", "museum") else 0) + (30 if tagish else 0)
        t = texts.get(tags["wikidata"]) or {}   # hand-written card (config poi.texts): label, desc, wiki, wiki_de
        extra.append((score, {"n": t.get("label") or n, "k": "l", "x": round(float(p[0]), 1), "y": round(float(p[1]), 1), "z": round(z),
                              "d": t.get("desc", ""), "w": t.get("wiki", ""), "wd": t.get("wiki_de", ""), "q": tags["wikidata"]}))
    extra = [e for _, e in sorted(extra, key=lambda t: -t[0])[:ex["max"]]]
    wd = wikidata(cfg, [e["q"] for e in extra if e["q"]])   # curated: texts + both titles come from config only
    for e in extra:
        info = wd.get(e["q"], {})
        d = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", info.get("desc", "")).strip()
        if not e["d"] and len(d.split()) >= pc["min_desc_words"]:
            e["d"] = d[:1].upper() + d[1:] + ("" if d.endswith(".") else ".")
        e["w"] = e["w"] or info.get("wiki", "")
        e["wd"] = e["wd"] or info.get("dewiki", "")
    for e in extra:  # drop extras sitting on a better label (church tower, museum wing, ...)
        if all(np.hypot(e["x"] - l["x"], e["y"] - l["y"]) > pc["dedupe_px"] for l in labels):
            labels.append(e)
    labels += quarter_labels(cfg, args.district, pr, size, els)
    for i, l in enumerate(labels):
        l["r"] = i + 1
    data = {"v": 1, "key": key, "district": args.district, "size": size, "origin_px": origin, "labels": labels,
            "ui": {"fonts": cfg["ui"]["fonts"], "colours": cfg["ui"]["colours"], **cfg["ui"]["labels"]}}
    out_dir.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), "utf-8")
    print(f"  {n_cur} curated, {len(labels) - n_cur} OSM extras, {sum(l['k'] == 'd' for l in labels)} quarters -> {out_json}")
    for l in labels:
        print(f"   {l['r']:3d} {l['k']} {l['n'][:34]:34s} x {l['x']:7.0f} y {l['y']:6.0f} z {l['z']:4d}  {l['d'][:60]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
