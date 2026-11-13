"""History layer (#23): year built + short history notes per building / landmark -> out/tiles/<district>_history/.

Sources (all open, cached in data/raw/history/, one request set per district area):
  OSM building tags (start_date, building:year, year_of_construction, construction_date, heritage) from the cached
    buildings_* Overpass file of 01_fetch_data (no new query). ODbL.
  LfDH Hessen Baudenkmal WFS (config history.lfdh_*): listed-monument polygons + German description; the first year
    (or century) in the text dates the monument. dl-de/by-2.0, "Landesamt für Denkmalpflege Hessen".
  Wikidata (CC0): items with coordinates + inception / opening in the area (one SPARQL bbox query), and the
    landmarks of poi.json (10_poi) by QID: inception, opening, significant events with dates.
  Curated English notes for the main landmarks: config history.curated (win over Wikidata).
Output:
  history.json  eras, landmark notes (by poi label name), dated buildings (year, source, name, mosaic px), coverage.
  history.png   mosaic / raster_scale, 8-bit grey code per px: 0 = no building, 1 = building of unknown age, 2.. = year
                bucket (config code_from / code_step). Building px = visible depth px (>= min_z_m) whose back-projected
                ground point lies in an OSM footprint (or a dated LfDH monument polygon).
                blocks = full-mosaic block_px blocks with dated px (viewer uploads only those, DECISIONS T31).
"""
from __future__ import annotations

import hashlib
import html
import importlib
import json
import re
import sys
from pathlib import Path
from typing import Any

import numpy as np
import requests
import shapely
from PIL import Image
from pyproj import Transformer
from shapely.geometry import Point, shape

from common import base_args, load_config, path, render_frame, resolve_squares, union_bbox

life = importlib.import_module("09_life")
poi = importlib.import_module("10_poi")

YEAR_RE = re.compile(r"(?<!\d)(\d{4})(?!\d)")
WAR_RE = re.compile(r"zerst|Krieg|Bomb|Luftangriff|Wiederaufbau|wiederaufgebaut|Brand", re.I)
CENT_RE = re.compile(r"(?<!\d)(\d{1,2})\.\s*(?:Jh|Jahrhundert)|\bC(\d{1,2})\b")
EVENT_RE = re.compile(r"(zerstört|Zerstörung|Wiederaufbau|wiederaufgebaut|rekonstruiert|Rekonstruktion)[^.;]{0,60}?(\d{4})"
                      r"|(\d{4})[^.;]{0,40}?(zerstört|Zerstörung|Wiederaufbau|wiederaufgebaut|rekonstruiert)")


def parse_year(v: str, hc: dict[str, Any]) -> tuple[int, bool] | None:
    """First plausible year in a tag / text -> (year, approx). Centuries -> mid-century (approx)."""
    lo, hi = hc["year_range"]
    for m in YEAR_RE.finditer(v or ""):
        y = int(m[1])
        if lo <= y <= hi:
            if WAR_RE.search(v[max(0, m.start() - 50):m.end() + 50]) and 1939 <= y <= 1955:
                continue   # "1944 zerstört / Wiederaufbau 1952": damage or rebuild, not the build year
            approx = bool(re.search(rf"(~|um|ca\.?|circa|before|after|{y}s)", v[max(0, m.start() - 6):m.end() + 1]))
            return y, approx
    m = CENT_RE.search(v or "")
    if m:
        c = int(m[1] or m[2])
        if 8 <= c <= 21:
            return (c - 1) * 100 + hc["century_mid"], True
    return None


def first_sentence(text: str, n: int) -> str:
    t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()
    t = re.sub(r"^(Baubeschreibung|Geschichte|Beschreibung)\s*:?\s*", "", t)
    s = re.split(r"(?<=[a-zäöüß)\]])\. ", t, maxsplit=1)[0]
    s = s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + " ..."
    return s if s.endswith((".", "...")) else s + "."


def get_json(url: str, params: dict[str, Any], hc: dict[str, Any], ua: str) -> Any:
    r = requests.get(url, params=params, headers={"User-Agent": ua, "Accept": "application/json"}, timeout=hc["timeout_s"])
    r.raise_for_status()
    return r.json()


def cached(p: Path, force: bool, make: Any) -> Any:
    if p.exists() and not force:
        return json.loads(p.read_text("utf-8"))
    data = make()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    tmp.replace(p)
    return data


def fetch_lfdh(hc: dict[str, Any], ua: str, box: tuple[int, ...]) -> list[dict[str, Any]]:
    feats: list[dict[str, Any]] = []
    while True:
        js = get_json(hc["lfdh_wfs"], {"SERVICE": "WFS", "VERSION": "2.0.0", "REQUEST": "GetFeature", "TYPENAMES": hc["lfdh_layer"],
                                       "OUTPUTFORMAT": "application/json", "SRSNAME": "EPSG:25832", "COUNT": hc["lfdh_page"],
                                       "STARTINDEX": len(feats), "BBOX": "{},{},{},{},EPSG:25832".format(*box)}, hc, ua)
        got = js.get("features", [])
        feats += got
        print(f"  LfDH: {len(feats)} features")
        if len(got) < hc["lfdh_page"]:
            return feats


def fetch_wd_area(hc: dict[str, Any], ua: str, box: tuple[int, ...], crs: str) -> list[dict[str, str]]:
    tr = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    (w, e), (s, n) = tr.transform([box[0], box[2]], [box[1], box[3]])
    q = f"""SELECT ?item ?coord ?inception ?opening ?gone ?her ?itemLabel ?wiki WHERE {{
  SERVICE wikibase:box {{ ?item wdt:P625 ?coord .
    bd:serviceParam wikibase:cornerSouthWest "Point({w} {s})"^^geo:wktLiteral .
    bd:serviceParam wikibase:cornerNorthEast "Point({e} {n})"^^geo:wktLiteral . }}
  OPTIONAL {{ ?item wdt:P571 ?inception }} OPTIONAL {{ ?item wdt:P1619 ?opening }}
  OPTIONAL {{ ?item wdt:P576 ?gone }} OPTIONAL {{ ?item wdt:P1435 ?her }}
  OPTIONAL {{ ?wiki schema:about ?item ; schema:isPartOf <https://en.wikipedia.org/> }}
  FILTER(BOUND(?inception) || BOUND(?opening))
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en,de". }} }}"""
    js = get_json(hc["wikidata_sparql"], {"query": q, "format": "json"}, hc, ua)
    return [{k: v["value"] for k, v in b.items()} for b in js["results"]["bindings"]]


def fetch_wd_entities(hc: dict[str, Any], ua: str, qids: list[str]) -> dict[str, Any]:
    """QID -> {label, inception, opening, events: [[year, event QID]]}; then event labels."""
    out: dict[str, Any] = {}
    ev_ids: set[str] = set()
    for i in range(0, len(qids), 50):
        js = get_json(hc["wikidata_api"], {"action": "wbgetentities", "ids": "|".join(qids[i:i + 50]), "props": "claims|labels",
                                          "languages": "en", "format": "json"}, hc, ua)
        for q, ent in js.get("entities", {}).items():
            cl = ent.get("claims", {})

            def years(p: str) -> list[str]:
                return [c["mainsnak"].get("datavalue", {}).get("value", {}).get("time", "") for c in cl.get(p, [])]
            evs = []
            for c in cl.get("P793", []):
                v = c["mainsnak"].get("datavalue", {}).get("value", {}).get("id")
                t = [qq.get("datavalue", {}).get("value", {}).get("time", "") for k in ("P585", "P580") for qq in c.get("qualifiers", {}).get(k, [])]
                if v and t:
                    evs.append([t[0], v])
                    ev_ids.add(v)
            out[q] = {"label": ent.get("labels", {}).get("en", {}).get("value", ""), "inception": years("P571"),
                      "opening": years("P1619"), "events": evs}
    ids = sorted(ev_ids)
    labels: dict[str, str] = {}
    for i in range(0, len(ids), 50):
        js = get_json(hc["wikidata_api"], {"action": "wbgetentities", "ids": "|".join(ids[i:i + 50]), "props": "labels",
                                          "languages": "en", "format": "json"}, hc, ua)
        labels.update({q: e.get("labels", {}).get("en", {}).get("value", "") for q, e in js.get("entities", {}).items()})
    out["_event_labels"] = labels
    return out


def wd_year(t: str) -> int | None:
    m = re.match(r"([+-]\d+)-", t or "")
    return int(m[1]) if m else None


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    if not args.district:
        print("19_history needs --district (history px are per district mosaic)")
        return 1
    cfg = load_config()
    hc, ua = cfg["history"], cfg["osm"]["user_agent"]
    squares = resolve_squares(cfg, args)
    crop = poi.mosaic_crop(cfg, args.district)
    if not crop:
        print(f"need {args.district} mosaics with one common crop (05_stitch.py)")
        return 1
    origin, size = crop
    out_dir = path(cfg, "tiles") / f"{args.district}_history"
    poi_json = path(cfg, "tiles") / f"{args.district}_ui" / "poi.json"
    if not poi_json.exists():
        print(f"need {poi_json} (10_poi.py)")
        return 1
    area = union_bbox([render_frame(cfg, s)["ground_extent"] for s in squares])
    from osm_ground import find_osm
    bsrc = find_osm(path(cfg, "raw") / "osm", area, "buildings")
    m = cfg["osm"]["margin_m"]
    box = (int(area[0] - m), int(area[1] - m), int(area[2] + m) + 1, int(area[3] + m) + 1)
    tag = "{}_{}_{}_{}".format(*box)
    raw = path(cfg, "raw") / "history"
    key = hashlib.sha1(json.dumps([hc, cfg["ui"]["colours"], cfg["ui"]["fonts"], Path(__file__).stat().st_mtime, origin, size, bsrc.name, poi_json.stat().st_mtime], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    out_json = out_dir / "history.json"
    if out_json.exists() and not args.force and json.loads(out_json.read_text("utf-8")).get("key") == key and (out_dir / "history.png").exists():
        print(f"skip {out_json} (up to date)")
        return 0

    # ---- fetch (cached) ---------------------------------------------------------------------------------------------
    lfdh = cached(raw / f"lfdh_{tag}.json", False, lambda: fetch_lfdh(hc, ua, box))
    wd_area = cached(raw / f"wikidata_{tag}.json", False, lambda: fetch_wd_area(hc, ua, box, cfg["crs"]))
    labels = json.loads(poi_json.read_text("utf-8"))["labels"]
    qids = sorted({l["q"] for l in labels if l.get("q")})
    ent_p = raw / "wikidata_entities.json"
    ents = json.loads(ent_p.read_text("utf-8")) if ent_p.exists() else {}
    if any(q not in ents for q in qids):
        new = fetch_wd_entities(hc, ua, [q for q in qids if q not in ents])
        ents = {**ents, **new, "_event_labels": {**ents.get("_event_labels", {}), **new["_event_labels"]}}
        ent_p.write_text(json.dumps(ents, ensure_ascii=False), "utf-8")
    print(f"{args.district}: OSM {bsrc.name}, LfDH {len(lfdh)} monuments, Wikidata {len(wd_area)} dated items, {len(qids)} landmark QIDs")

    # ---- buildings ---------------------------------------------------------------------------------------------------
    els = [e for e in poi.load_elements(bsrc, cfg["crs"]) if "building" in e["tags"] and e["geom"].geom_type in ("Polygon", "MultiPolygon")]
    geoms = [e["geom"] for e in els]
    tree = shapely.STRtree(geoms)
    B: list[dict[str, Any]] = [{"t": e["tags"]} for e in els]   # per OSM building: y, approx, src, listed, note
    for b in B:
        t = b["t"]
        for k in ("start_date", "building:year", "year_of_construction", "construction_date"):
            if t.get(k) and (r := parse_year(t[k], hc)):
                b.update(y=r[0], ap=r[1], src="osm")
                break
        if t.get("heritage"):
            b["listed"] = True
    # LfDH polygons -> buildings they cover (match_share of the building area)
    lf_polys = []
    for f in lfdh:
        pr = f.get("properties", {})
        if pr.get("designationLegalDefinition") in hc["lfdh_skip_types"] or not f.get("geometry"):
            continue
        try:
            g = shape(f["geometry"]).buffer(0)
        except Exception:
            continue
        txt = pr.get("legalFoundationDocument") or ""
        yr = parse_year(re.sub(r"<[^>]+>", " ", html.unescape(txt)), hc)
        ev = sorted({int(mm[2] or mm[3]) for mm in EVENT_RE.finditer(html.unescape(txt))})
        lf_polys.append((g, yr, first_sentence(txt, hc["note_chars"]), pr.get("publicationSource", ""), ev))
    n_lf_matched = 0
    for g, yr, note, url, ev in lf_polys:
        hit = False
        for i in tree.query(g):
            gi = geoms[i]
            if gi.area <= 0 or gi.intersection(g).area / gi.area < hc["match_share"]:
                continue
            hit = True
            b = B[i]
            b["listed"] = True
            b.setdefault("de", note)
            b.setdefault("url", url)
            if ev:
                b["ev"] = ev
            if yr and "y" not in b:
                b.update(y=yr[0], ap=yr[1], src="lfdh")
        n_lf_matched += hit
    # Wikidata points -> building containing them
    tr = Transformer.from_crs("EPSG:4326", cfg["crs"], always_xy=True)
    n_wd = 0
    for it in wd_area:
        if it.get("gone"):
            continue
        mm = re.match(r"Point\(([-\d.]+) ([-\d.]+)\)", it["coord"])
        yv = wd_year(it.get("inception") or it.get("opening") or "")
        if not mm or not yv:
            continue
        p = Point(*tr.transform(float(mm[1]), float(mm[2])))
        cand = [i for i in tree.query(p) if geoms[i].contains(p)]
        if not cand:
            continue
        b = B[min(cand, key=lambda i: geoms[i].area)]
        b.setdefault("q", it["item"].rsplit("/", 1)[-1])
        if "y" not in b and hc["year_range"][0] <= yv <= hc["year_range"][1]:
            b.update(y=yv, ap=False, src="wikidata")
            n_wd += 1
    by_q = {}
    for i, b in enumerate(B):
        q = b["t"].get("wikidata") or b.get("q")
        if q:
            by_q.setdefault(q, i)

    # ---- landmarks (poi.json labels) -----------------------------------------------------------------------------------
    evl = ents.get("_event_labels", {})
    marks: dict[str, Any] = {}
    for l in labels:
        if l["k"] != "l":
            continue
        q, cur, en = l.get("q", ""), hc["curated"].get(l.get("q", ""), {}), ents.get(l.get("q", ""), {})
        bi = by_q.get(q)
        b = B[bi] if bi is not None else {}
        # building year first (OSM / LfDH): Wikidata inception of a museum is often the institution, not the house
        wy = next((wd_year(t) for t in en.get("inception", []) + en.get("opening", []) if wd_year(t)), None)
        y = cur.get("y") or b.get("y") or wy
        src = "curated" if cur.get("y") else b.get("src", "") if b.get("y") else "wikidata" if y else ""
        kw = re.compile("|".join(hc["event_words"]), re.I)
        events = sorted({(wd_year(t), evl.get(v, "")) for t, v in en.get("events", []) if wd_year(t) and kw.search(evl.get(v, ""))})
        note = cur.get("note", "")
        if not note and y:
            note = f"Built {'around ' if b.get('ap') and src == b.get('src') else ''}{y}." if not events else ""
        if not note and events:
            note = " ".join(f"{e[1][:1].upper()}{e[1][1:]} {e[0]}." for e in events[:3])
        if not (y or note or b.get("de")):
            continue
        marks[l["n"]] = {"y": y, "ap": bool(b.get("ap")) if src == b.get("src") else False, "src": src, "note": note,
                         "ev": [list(e) for e in events[:4]], "listed": bool(b.get("listed")), "de": b.get("de", ""), "url": b.get("url", "")}

    # ---- raster: dated building px -------------------------------------------------------------------------------------
    pr = life.Proj(cfg, origin)
    W, H = size
    k = hc["raster_scale"]
    hm_p = raw / f"heights_{args.district}_{k}.npy"   # sampled height map (re-runs skip the depth reads)
    if hm_p.exists() and not args.force:
        hs = np.load(hm_p)
    else:
        print("  height map ...")
        hm, _ = life.height_map(cfg, squares, origin, size)
        hs = np.ascontiguousarray(hm[k // 2::k, k // 2::k])
        del hm
        np.save(hm_p, hs)
    Hs, Ws = hs.shape
    # code per px (1 byte, history.png = grey PNG): 0 = no building, 1 = building of unknown age,
    # 2.. = dated: 2 + (year - code_from) // code_step (viewer decodes to the bucket middle)
    c0, cs = hc["code_from"], hc["code_step"]
    code_of = lambda y: int(np.clip(2 + (y - c0) // cs, 2, 255))  # noqa: E731
    code = np.zeros((Hs, Ws), np.uint8)
    yy, xx = np.nonzero(np.isfinite(hs) & (hs >= hc["min_z_m"]))
    z = hs[yy, xx]
    w = (np.c_[xx * k + k / 2, yy * k + k / 2 - pr.uz * z] - pr.t) @ np.linalg.inv(pr.A).T   # visible point on the ground plan
    del z
    buf = hc["footprint_buffer_m"]
    bcode = np.array([code_of(b["y"]) if "y" in b else 1 for b in B], np.uint8)
    btree = shapely.STRtree([g.buffer(buf) for g in geoms])
    area = np.array([g.area for g in geoms])
    best = np.full(len(xx), np.inf)
    hit = np.zeros(len(xx), np.uint8)
    step = 1_000_000
    for i in range(0, len(xx), step):   # every building px -> smallest footprint around its ground point
        pts = shapely.points(w[i:i + step])
        pi, bi = btree.query(pts, predicate="intersects")
        pi += i
        o = np.argsort(-area[bi])   # big first, small last: small wins shared walls
        pi, bi = pi[o], bi[o]
        hit[pi] = bcode[bi]
        best[pi] = area[bi]
    # LfDH monuments with a year: their polygon dates building px that have no OSM year yet
    lt = [(g.buffer(buf), code_of(yr[0])) for g, yr, *_ in lf_polys if yr]
    if lt:
        ltree = shapely.STRtree([g for g, _ in lt])
        for i in range(0, len(xx), step):
            pi, li = ltree.query(shapely.points(w[i:i + step]), predicate="intersects")
            pi += i
            m = hit[pi] <= 1
            hit[pi[m]] = np.array([lt[j][1] for j in li[m]], np.uint8)
    code[yy, xx] = hit
    del w, best
    bp = hc["block_px"]
    bk = bp // k
    occ = code > 0
    blocks = sorted({(int(x) // bk, int(y) // bk) for y, x in zip(*np.nonzero(occ))})
    out_dir.mkdir(parents=True, exist_ok=True)
    Image.fromarray(code, "L").save(out_dir / "history.png", optimize=True)

    # ---- json + coverage ----------------------------------------------------------------------------------------------
    dated = [i for i, b in enumerate(B) if "y" in b]
    blds = []
    for i in dated:
        b, c = B[i], geoms[i].representative_point()
        p = pr.img(np.array([[c.x, c.y]]), 0.0)[0]
        if 0 <= p[0] < W and 0 <= p[1] < H:
            blds.append({"y": b["y"], "s": b["src"][0], "n": b["t"].get("name", ""), "x": round(float(p[0])), "yy": round(float(p[1]))})
    inview = [i for i in range(len(B)) if (lambda pt: 0 <= pt[0] < W and 0 <= pt[1] < H)(pr.img(np.array([[geoms[i].representative_point().x, geoms[i].representative_point().y]]), 0.0)[0])]
    dated_in = sum(1 for i in inview if "y" in B[i])
    src_n = {s: sum(1 for i in inview if B[i].get("src") == s) for s in ("osm", "lfdh", "wikidata")}
    n_land = sum(1 for l in labels if l["k"] == "l")
    cov = {"osm_buildings_in_view": len(inview), "dated_buildings": dated_in, "dated_share": round(dated_in / max(1, len(inview)), 4),
           "by_source": src_n, "listed_in_view": sum(1 for i in inview if B[i].get("listed")),
           "lfdh_monuments": len(lfdh), "lfdh_matched_to_buildings": n_lf_matched, "wikidata_dated_items": len(wd_area), "wikidata_new_years": n_wd,
           "building_px": int(occ.sum()), "dated_px_share_of_buildings": round(float((code > 1).sum()) / max(1, float(occ.sum())), 4),
           "landmarks": n_land, "landmarks_with_year": sum(1 for v in marks.values() if v["y"]),
           "landmarks_with_note": sum(1 for v in marks.values() if v["note"]), "landmarks_curated": sum(1 for v in marks.values() if v["src"] == "curated" or v["note"] in [c.get("note") for c in hc["curated"].values()])}
    data = {"v": 1, "key": key, "district": args.district, "size": size, "scale": k, "block_px": bk, "code_from": c0, "code_step": cs, "blocks": [list(b) for b in blocks],
            "eras": [{"to": e[0], "label": e[1], "hex": e[2]} for e in hc["eras"]], "ui": {**hc["ui"], "colours": cfg["ui"]["colours"], "fonts": cfg["ui"]["fonts"]}, "quarters": hc["quarters"],
            "landmarks": marks, "buildings": blds, "coverage": cov,
            "credits": "History: OpenStreetMap (ODbL), Landesamt für Denkmalpflege Hessen (dl-de/by-2.0), Wikidata (CC0)"}
    out_json.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), "utf-8")
    print(f"  -> {out_json} + history.png ({Ws}x{Hs}, {len(blocks)} blocks)")
    print("  coverage:", json.dumps(cov, ensure_ascii=False))
    for n, v in list(marks.items())[:30]:
        print(f"   {n[:28]:28s} {v['y'] or '':>5} {v['src']:9s} {v['note'][:70]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
