"""History layer (#23): year built + short history notes per building / landmark -> out/tiles/<district>_history/.

Sources (all open, cached in data/raw/history/, one request set per district area):
  OSM building tags (start_date, building:year, year_of_construction, construction_date, heritage) from the cached
    buildings_* Overpass file of 01_fetch_data (no new query). ODbL.
  LfDH Hessen Baudenkmal WFS (config history.lfdh_*): listed-monument polygons + German description; the first year
    (or century) in the text dates the monument. dl-de/by-2.0, "Landesamt für Denkmalpflege Hessen".
  Wikidata (CC0): items with coordinates + inception / opening in the area (one SPARQL bbox query), and the
    landmarks of poi.json (10_poi) by QID: inception, opening, significant events with dates.
  Landmarks: config history.landmarks (hand-checked against Wikipedia de/en + Wikidata + LfDH, docs/HISTORY_AUDIT.md):
    built / original / rebuilt / note; win over everything else.
Years (v2, owner 2026-11-13): every building has b = year the STANDING structure dates from, o = first built (if it
  differs) and r = rebuilt (year / range). A house burnt out in 1944 and rebuilt in 1953 has b 1953, o 1405.
  LfDH texts: rebuild sentences (Wiederaufbau / rekonstruiert / weitgehend Kopie ...) give b; damage to a roof, a gable
  or the interior only keeps the original year (r says "repaired"). Then config history.fixes (single buildings: OSM
  name or LfDH address) and history.areas (Neue Altstadt 2012-2018 ...: undated buildings in a polygon).
Output:
  history.json  code_years (bucket per code), hist (dated buildings per code: slider scale), landmark history (by poi
                label name), dated buildings (built, original, rebuilt, source, name, mosaic px), coverage.
  blocks/*.png  full-res code blocks (block_px), lo.png = whole city / lo_factor; code = mosaic / raster_scale, RGB: r = year code (0 = no building, 1 = unknown age, 2.. = year bucket, config
                code_steps), g = plot code (earlier building on the plot until the war) + 128 if the year is estimated. Building px = visible depth px (>= min_z_m) whose back-projected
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

REB_RE = re.compile(r"Wiederaufbau|wiederaufgebaut|wieder aufgebaut|wiederhergestellt|Wiederherstellung|rekonstru|Rekonstru|Rekostru"
                    r"|Kopie\b|kopiert|neu errichtet|erneuert", re.I)
DMG_RE = re.compile(r"zerst|Krieg|Bomb|Luftangriff|ausgebrannt|abgetragen|spreng", re.I)
# a rebuild of the whole house (wins over PART_RE)
FULL_RE = re.compile(r"vollständig|Grundmauern|völlig|Obergeschosse|abgetragen|neu errichtet|Rekon?struktion (?:von [\d\s/-]+)?des"
                     r"|zerstörten Original|weitgehende?r? (?:Kopie|kopiert|rekonstruiert)|nach (?:schwerer |starker )?(?:Kriegs)?zerstörung"
                     r"|Wiederaufbau der Ruine", re.I)
PAREN_FULL_RE = re.compile(r"\((?:1944 zerstört, )?weitgehend (?:Kopie|kopiert|rekonstruiert)\)", re.I)   # "(weitgehend rekonstruiert)"
# only a part was rebuilt / damaged lightly: the year stays the original one
PART_RE = re.compile(r"Dach|Inner|Interieur|Treppe|Erdgeschoss|Giebel|Farbigkeit|Sgraffit|Attika|Balkon|Brunnen|Becken|Figur|Statue|Relief"
                     r"|Fenster|Portal|Erker|Turmhelm|Laden|Raumschale|Ausstattung|Fassung|Bauplastik|Dekor|Gitter|Wandbild|Glas|gruppe"
                     r"|teilw|leicht|partiell", re.I)
NEIGH_RE = re.compile(r"Nachbar|benachbart|seitlich|gegenüber|Nr\. ?\d", re.I)   # the sentence is about another house
SURVIVED_RE = re.compile(r"kaum zerstört|unbeschadet|unbeschädigt|überstand|überdauert|überstanden", re.I)
YTOK_RE = re.compile(r"(?<!\d)(\d{4})(?:\s*(?:-|–|/|bis|und)\s*(\d{2,4}))?(?!\d)")


def year_tokens(s: str) -> list[tuple[int, int, int]]:
    """4-digit years and ranges ("1946-51", "1955/56", "1959 bis 1962") -> [(pos, start, end)]."""
    out = []
    for m in YTOK_RE.finditer(s):
        a, b = int(m[1]), m[2]
        e = a if not b else int(b) if len(b) == 4 else a // 100 * 100 + int(b) if len(b) == 2 else a
        out.append((m.start(), a, e if a <= e <= a + 30 else a))
    return out


def parse_lfdh(txt: str, hc: dict[str, Any]) -> dict[str, Any]:
    """LfDH description -> {o: original year, ap, b: year the standing building dates from, r: rebuilt text, kind}.
    kind: "" (no rebuild), "rebuilt" (standing building = post-war rebuild / reconstruction) or "repaired" (war damage
    to roof / gable / interior only, or "partly": the year stays the original one). Rules checked by hand against all
    centre texts (docs/HISTORY_AUDIT.md)."""
    rc = hc["rebuild"]
    t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", txt or "")))
    sents = [p for p in re.split(r"(?<=[a-zäöüß)\]0-9])\.\s|;\s|\s-\s", t) if p.strip()]
    rb = [p for p in sents if REB_RE.search(p)]
    orig_txt = " ".join(p for p in sents if p not in rb) or t
    yo = parse_year(orig_txt, hc) or parse_year(t, hc)
    res: dict[str, Any] = {"o": yo[0] if yo else None, "ap": bool(yo and yo[1]), "b": None, "r": "", "kind": ""}
    if not yo or yo[0] >= rc["war_from"]:
        res["b"] = res["o"]
        return res   # post-war building: "Wiederaufbau" names the era, not a rebuild of this house
    full, part, years = False, False, []
    for p in rb:
        if NEIGH_RE.search(p):
            continue
        paren = PAREN_FULL_RE.search(p)
        late = [a for _, a, _ in year_tokens(p) if rc["war_from"] <= a <= hc["year_range"][1]]
        if not (DMG_RE.search(p) or paren or FULL_RE.search(p) and late):
            continue   # "in rekonstruierter Farbigkeit", "Kopie" of a statue, "Wiederaufbau" as an era name ...
        if not paren and (PART_RE.search(p) and not FULL_RE.search(p) or SURVIVED_RE.search(t)):
            part = True
            continue
        full = True
        m = REB_RE.search(p)
        toks = [(abs(pos - m.start()), a, e) for pos, a, e in year_tokens(p)
                if rc["war_from"] <= a <= hc["year_range"][1] and abs(pos - m.start()) <= rc["year_near_chars"]]
        if toks:
            years.append(min(toks)[1:])
    if full:
        if years:
            a, e = years[0]
            res.update(b=e, r=f"{a}" if a == e else f"{a}-{e}", kind="rebuilt")
        else:
            res.update(b=rc["unknown_year"], r="after the war", kind="rebuilt", bap=True)
    else:
        res["b"] = res["o"]
        if part:
            res.update(r="war damage repaired", kind="repaired")
    return res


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
    # per OSM building: y = year the standing building dates from (raster + slider), o = first built, r = rebuilt text,
    # ap = approx, src, listed, de / url = LfDH text + link, site = LfDH address
    B: list[dict[str, Any]] = [{"t": e["tags"]} for e in els]
    for b in B:
        t = b["t"]
        for k in ("start_date", "building:year", "year_of_construction", "construction_date"):
            if t.get(k) and (r := parse_year(t[k], hc)):
                b.update(y=r[0], o=r[0], ap=r[1], src="osm")
                break
        if t.get("heritage"):
            b["listed"] = True
    # LfDH polygons -> buildings they cover (match_share of the building area)
    lf_polys: list[dict[str, Any]] = []
    n_kind = {"rebuilt": 0, "repaired": 0}
    for f in lfdh:
        pr = f.get("properties", {})
        if pr.get("designationLegalDefinition") in hc["lfdh_skip_types"] or not f.get("geometry"):
            continue
        try:
            g = shape(f["geometry"]).buffer(0)
        except Exception:
            continue
        txt = pr.get("legalFoundationDocument") or ""
        if re.search(hc["lfdh_skip_text"], re.sub(r"<[^>]+>", " ", html.unescape(txt)).strip()):
            continue
        lf_polys.append({"g": g, "p": parse_lfdh(txt, hc), "note": first_sentence(txt, hc["note_chars"]),
                         "url": pr.get("publicationSource", ""), "site": (pr.get("siteName") or "").rsplit("_", 1)[-1].strip()})
    for fx in hc["fixes"]:   # LfDH-address fixes also date the polygon itself (raster fallback below)
        for lp in lf_polys:
            if fx.get("lfdh") and lp["site"] == fx["lfdh"]:
                lp["p"].update(b=fx["b"], o=fx.get("o"), r=fx.get("r", ""), kind="rebuilt" if fx.get("r") else "", ap=bool(fx.get("ap")))
    n_lf_matched = 0
    for lp in lf_polys:
        g, L = lp["g"], lp["p"]
        hit = False
        for i in tree.query(g):
            gi = geoms[i]
            if gi.area <= 0 or gi.intersection(g).area / gi.area < hc["match_share"]:
                continue
            hit = True
            b = B[i]
            b["listed"] = True
            b.setdefault("de", lp["note"])
            b.setdefault("url", lp["url"])
            b.setdefault("site", lp["site"])
            if L["kind"] == "rebuilt":   # a rebuild beats an OSM year (that one is the first-built year)
                b.update(y=L["b"], o=b.get("o") or L["o"], r=L["r"], ap=bool(L.get("bap")), src="lfdh")
            elif "y" not in b and L["b"]:
                b.update(y=L["b"], o=L["o"], ap=L["ap"], src="lfdh", r=L["r"])
            elif L["kind"] == "repaired":
                b.setdefault("r", L["r"])
        n_lf_matched += hit
        if hit and L["kind"]:
            n_kind[L["kind"]] += 1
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
            b.update(y=yv, o=yv, ap=False, src="wikidata")
            n_wd += 1
    by_q: dict[str, list[int]] = {}
    for i, b in enumerate(B):
        q = b["t"].get("wikidata") or b.get("q")
        if q:
            by_q.setdefault(q, []).append(i)

    # ---- hand fixes: single buildings (OSM name / LfDH address), areas, landmarks (docs/HISTORY_AUDIT.md) --------------
    def fix(b: dict[str, Any], f: dict[str, Any], src: str) -> None:
        o = f.get("o") or (b.get("o") if b.get("o") and b.get("o") != f["b"] and f.get("r") else None)   # keep the OSM / LfDH first year of a rebuilt house
        b.update(y=f["b"], o=o, r=f.get("r", ""), ap=bool(f.get("ap")), src=src)
        if f.get("note"):
            b["note"] = f["note"]
    n_fix = 0
    for fx in hc["fixes"]:
        idx = [i for i, b in enumerate(B) if ("osm" in fx and b["t"].get("name") == fx["osm"]) or ("lfdh" in fx and b.get("site") == fx["lfdh"])]
        if not idx and not any(lp["site"] == fx.get("lfdh") for lp in lf_polys):
            print(f"  WARN fix matched no building: {fx.get('osm') or fx.get('lfdh')}")
        for i in idx:
            fix(B[i], fx, "fix")
        n_fix += len(idx)
    n_area = {}
    for ar in hc["areas"]:
        poly = shapely.Polygon(ar["poly"])
        n = 0
        for i in tree.query(poly):
            if poly.contains(geoms[i].representative_point()) and not (ar.get("only_undated", True) and "y" in B[i]):
                fix(B[i], ar, "area")
                n += 1
        n_area[ar["name"]] = n
    LMC = hc["landmarks"]
    for q, f in LMC.items():
        if f.get("b") and f.get("building", True):
            for i in set(by_q.get(q, [])) | {i for i, b in enumerate(B) if b["t"].get("name") in f.get("osm", [])}:
                fix(B[i], f, "landmark")

    # ---- estimates for undated buildings (v3, owner 2026-11-14; rules + sources: docs/HISTORY_AUDIT.md "Estimates") -----
    n_est = estimate(B, geoms, tree, hc, cfg, area, raw)

    # ---- landmarks (poi.json labels) -----------------------------------------------------------------------------------
    # only hand-checked landmarks get a history block (owner 2026-11-13: no unchecked years on cards)
    marks: dict[str, Any] = {}
    for l in labels:
        if l["k"] != "l":
            continue
        f = LMC.get(l.get("q", ""))
        if not f:
            print(f"  WARN landmark not in history.landmarks (no card block): {l['n']} {l.get('q')}")
            continue
        bl = [B[i] for i in by_q.get(l.get("q", ""), [])]
        marks[l["n"]] = {"b": f.get("b"), "o": f.get("o"), "r": f.get("r", ""), "ap": bool(f.get("ap")), "note": f.get("note", ""),
                         "listed": any(x.get("listed") for x in bl) or bool(f.get("listed")),
                         "url": next((x["url"] for x in bl if x.get("url")), "")}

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
    # code per px (1 byte, history.png = grey PNG): 0 = no building, 1 = building of unknown age, 2.. = year bucket
    # (config code_steps: [from year, bucket years]; 1-year buckets in the busy recent past). code_years -> viewer.
    starts: list[int] = []
    for (ya, st_), (yb, _) in zip(hc["code_steps"], hc["code_steps"][1:]):
        starts += list(range(ya, yb, st_))
    if len(starts) > 254:
        raise SystemExit(f"history.code_steps make {len(starts)} buckets (max 254)")
    starts_a = np.array(starts)
    code_years = [None, None] + [[a, b - 1] for a, b in zip(starts, starts[1:] + [hc["code_steps"][-1][0]])]
    code_of = lambda y: int(2 + max(0, np.searchsorted(starts_a, y, side="right") - 1))  # noqa: E731
    code = np.zeros((Hs, Ws), np.uint8)
    yy, xx = np.nonzero(np.isfinite(hs) & (hs >= hc["min_z_m"]))
    z = hs[yy, xx]
    w = (np.c_[xx * k + k / 2, yy * k + k / 2 - pr.uz * z] - pr.t) @ np.linalg.inv(pr.A).T   # visible point on the ground plan
    del z
    buf = hc["footprint_buffer_m"]
    bcode = np.array([code_of(b["y"]) if "y" in b else 1 for b in B], np.uint8)
    # G channel: predecessor code (1 + (year - code_from) // 10: an earlier building stood here from then until the war,
    # history.estimate.destroyed) + 128 if the year is estimated
    pc_of = lambda y: int(np.clip(1 + (y - hc["code_steps"][0][0]) // 10, 1, 127))  # noqa: E731
    gcode = np.array([(pc_of(b["p"]) if b.get("p") else 0) + (128 if b.get("est") else 0) for b in B], np.uint8)
    hit2 = np.zeros(len(xx), np.uint8)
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
        hit2[pi] = gcode[bi]
        best[pi] = area[bi]
    # LfDH monuments with a year: their polygon dates building px that have no OSM year yet
    lt = [(lp["g"].buffer(buf), code_of(lp["p"]["b"])) for lp in lf_polys if lp["p"]["b"]]
    if lt:
        ltree = shapely.STRtree([g for g, _ in lt])
        for i in range(0, len(xx), step):
            pi, li = ltree.query(shapely.points(w[i:i + step]), predicate="intersects")
            pi += i
            m = (hit[pi] <= 1) | (hit2[pi] >= 128)   # undated or only estimated: the monument year wins
            hit[pi[m]] = np.array([lt[j][1] for j in li[m]], np.uint8)
            hit2[pi[m]] = 0
    code[yy, xx] = hit
    code2 = np.zeros_like(code)
    code2[yy, xx] = hit2
    del w, best
    bp = hc["block_px"]
    bk = bp // k
    occ = code > 0
    blocks = sorted({(int(x) // bk, int(y) // bk) for y, x in zip(*np.nonzero(occ))})
    out_dir.mkdir(parents=True, exist_ok=True)
    # v4 (GPU memory): no full-size picture any more. lo.png = the whole city at 1 px = lo_factor code px (centre sample,
    # drawn when zoomed out); blocks/<bx>_<by>.png = full-res blocks with buildings, fetched by the viewer only while
    # visible + zoomed in (LRU, config ui.hi_max_blocks)
    rgb = np.dstack([code, code2, np.zeros_like(code)])
    del code2
    lf = hc["lo_factor"]
    Image.fromarray(np.ascontiguousarray(rgb[lf // 2::lf, lf // 2::lf]), "RGB").save(out_dir / "lo.png", optimize=True)
    bdir = out_dir / "blocks"
    if bdir.exists():
        for f in bdir.glob("*.png"):
            f.unlink()
    bdir.mkdir(parents=True, exist_ok=True)
    for bx, by in blocks:
        Image.fromarray(np.ascontiguousarray(rgb[by * bk:(by + 1) * bk, bx * bk:(bx + 1) * bk]), "RGB").save(bdir / f"{bx}_{by}.png", optimize=True)
    del rgb
    (out_dir / "history.png").unlink(missing_ok=True)

    # ---- json + coverage ----------------------------------------------------------------------------------------------
    def inside(i: int) -> bool:
        c = geoms[i].representative_point()
        pt = pr.img(np.array([[c.x, c.y]]), 0.0)[0]
        return bool(0 <= pt[0] < W and 0 <= pt[1] < H)
    inview = [i for i in range(len(B)) if inside(i)]
    blds, rows = [], []
    for i in inview:
        b, c = B[i], geoms[i].representative_point()
        if "y" not in b:
            continue
        rows.append(b)
        p = pr.img(np.array([[c.x, c.y]]), 0.0)[0]
        blds.append({k2: v for k2, v in {"y": b["y"], "o": b.get("o") if b.get("o") != b["y"] else None, "r": b.get("r") or None, "s": b["src"][0],
                                        "n": b["t"].get("name", "") or b.get("site", ""), "x": round(float(p[0])), "yy": round(float(p[1]))}.items() if v is not None})
    # buildings per year code (dated, in view): the viewer's slider scale (equal building counts per stretch, config ui.quantile_mix)
    est_l = [x for x, b in zip(blds, rows) if b.get("est")]
    for x, b in zip(blds, rows):
        if b.get("est"):
            x.update(e=1, z=b.get("zone", ""), k=b.get("ek", ""), p=b.get("p"))
    for x, b in zip(blds, rows):
        x["z"], x["p"], x["sa"] = b.get("zone", ""), b.get("p"), b.get("src") == "area"
    tsv = blds
    moments = key_moments(hc, tsv, labels)
    blds = [{k2: v for k2, v in x.items() if k2 not in ("z", "p", "sa") or v} for x in blds if not x.get("e")]
    for x in blds:
        x.pop("sa", None)
    hist = [0] * 256   # slider scale: real dates only (estimates are spread over whole eras)
    for x in blds:
        hist[code_of(x["y"])] += 1
    dated_in = len(blds)
    src_n = {s_: sum(1 for i in inview if B[i].get("src") == s_) for s_ in ("osm", "lfdh", "wikidata", "fix", "area", "landmark", "est")}
    cov = {"osm_buildings_in_view": len(inview), "dated_buildings": dated_in, "dated_share": round(dated_in / max(1, len(inview)), 4),
           "by_source": src_n, "rebuilt_in_view": sum(1 for i in inview if B[i].get("r") and B[i].get("o") and B[i]["o"] != B[i].get("y")),
           "listed_in_view": sum(1 for i in inview if B[i].get("listed")), "lfdh_monuments": len(lfdh), "lfdh_matched_to_buildings": n_lf_matched,
           "lfdh_rebuild_texts_matched": n_kind, "fixes_applied": n_fix, "areas": n_area,
           "wikidata_dated_items": len(wd_area), "wikidata_new_years": n_wd,
           "building_px": int(occ.sum()), "dated_px_share_of_buildings": round(float((code > 1).sum()) / max(1, float(occ.sum())), 4),
           "landmarks": sum(1 for l in labels if l["k"] == "l"), "landmarks_checked": len(marks),
           "estimated_in_view": len(est_l), "estimated_by_zone_kind": n_est}
    data = {"v": 2, "key": key, "district": args.district, "size": size, "scale": k, "block_px": bk, "lo_factor": hc["lo_factor"], "code_size": [Ws, Hs], "code_years": code_years,
            "blocks": [list(b) for b in blocks], "hist": hist,
            "ui": {**hc["ui"], "destroyed": hc["estimate"]["destroyed"], "colours": cfg["ui"]["colours"], "fonts": cfg["ui"]["fonts"]},
            "landmarks": marks, "moments": moments, "buildings": blds, "coverage": cov, "credits": hc["credits"]}
    out_json.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), "utf-8")
    # audit list for docs/HISTORY_AUDIT.md (not deployed): every dated building with its years + source
    qa = path(cfg, "qa") / "history"
    qa.mkdir(parents=True, exist_ok=True)
    with open(qa / f"buildings_{args.district}.tsv", "w", encoding="utf-8") as fh:
        fh.write("built\toriginal\trebuilt\tsource\tname / LfDH address\tx\ty\tstadtteil\tkind\tpredecessor\n")
        for x in sorted(tsv, key=lambda x: (x["yy"] // 200, x["x"])):
            fh.write(f"{x['y']}\t{x.get('o', '')}\t{x.get('r', '')}\t{x['s']}\t{x['n']}\t{x['x']}\t{x['yy']}\t{x.get('z', '')}\t{x.get('k', '')}\t{x.get('p') or ''}\n")
    print(f"  -> {out_json} + lo.png + blocks/ ({Ws}x{Hs} code px, {len(blocks)} blocks of {bk})")
    print("  coverage:", json.dumps(cov, ensure_ascii=False))
    return 0


def key_moments(hc: dict[str, Any], rows: list[dict[str, Any]], labels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Key moments (config history.ui.moments) -> [{at, text, q, box, n}]: box (map px) = where buildings of the focus
    (Stadtteile / area / landmarks) change between the previous moment and this one (appear, or an earlier house appears
    / burns in the war), 5-95 % of them, padded; n = how many change (0 = nothing visible: warned)."""
    U, war = hc["ui"], hc["estimate"]["destroyed"]
    lab = {l.get("q"): (l["x"], l["y"]) for l in labels if l["k"] == "l"}
    mw, mh = U["moment_box_min_px"]
    out, prev = [], U["slider"][0]
    print("  key moments (year: buildings that change in focus):")
    for m in U["moments"]:
        a, b = prev, m["at"]
        def ch(x: dict[str, Any]) -> bool:
            ys = [x["y"]] + ([x["p"], war] if x.get("p") else [])
            return any(a < v <= b for v in ys)
        foc = [x for x in rows if (x.get("z") in m.get("zones", [])) or (m.get("area") and x.get("sa"))]
        qp = [lab[q] for q in m.get("q", []) if q in lab]
        near = [x for x in rows if any(abs(x["x"] - qx) < 120 and -60 < x["yy"] - qy < 1600 for qx, qy in qp)]   # label sits on the roof
        chg = [x for x in foc + near if ch(x)]
        pts = np.array([(x["x"], x["yy"]) for x in (chg or foc)] + list(qp), float).reshape(-1, 2)
        if not len(pts):   # #24: a moment whose places are not in this district (batches): left out
            print(f"   {b}: not in this district  {m['text'][:60]}")
            prev = b
            continue
        if len(pts) > 20:
            lo_, hi_ = np.percentile(pts, 5, axis=0), np.percentile(pts, 95, axis=0)
        else:
            lo_, hi_ = pts.min(axis=0), pts.max(axis=0)
        c, sz = (lo_ + hi_) / 2, np.maximum((hi_ - lo_) * 1.15, [mw, mh])
        box = [round(float(v)) for v in (c[0] - sz[0] / 2, c[1] - sz[1] / 2, c[0] + sz[0] / 2, c[1] + sz[1] / 2)]
        print(f"   {b}: {len(chg):5d}  {m['text'][:70]}" + ("   WARN nothing changes" if not chg else ""))
        fit = bool(m.get("zones") or m.get("area") or len(m.get("q", [])) != 1)   # fit the box; else fly to the one landmark
        out.append({"at": b, "text": m["text"], "q": m.get("q", []), "box": box, "fit": fit, "n": len(chg)})
        prev = b
    return out


def lod2_attrs(cfg: dict[str, Any], area: tuple[float, ...], raw: Path) -> np.ndarray:
    """LoD2 (HVBG CityGML) per building: centre x, y, roof type (first bldg:roofType, ALKIS code: 1000 flat, 2100 shed,
    3100 gable, 3200 hip, 3400 mansard ...), measured height (max). Regex scan like 02_prepare_scene; cached."""
    tag = "{}_{}_{}_{}".format(*[int(v) for v in area])
    cp = raw / f"lod2_attrs_{tag}.npy"
    if cp.exists():
        return np.load(cp)
    import mmap
    from common import intersects
    lod_dir = path(cfg, "raw") / "lod2"
    index = json.loads((lod_dir / "index.json").read_text("utf-8"))
    b_re = re.compile(rb'<bldg:Building gml:id="[^"]+".*?</bldg:Building>', re.S)
    rt_re = re.compile(rb"<bldg:roofType>(\d+)</bldg:roofType>")
    h_re = re.compile(rb"<bldg:measuredHeight[^>]*>([\d.]+)</bldg:measuredHeight>")
    pos_re = re.compile(rb"<gml:posList[^>]*>([^<]+)</gml:posList>")
    rows = []
    for n, e in index.items():
        f = lod_dir / f"{n}.gml"
        if not f.exists() or not intersects(tuple(e["bbox"]), tuple(area)):
            continue
        print(f"  LoD2 attrs {f.name}")
        with f.open("rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            for bm in b_re.finditer(mm):
                t = bm[0]
                pm = pos_re.search(t)
                if not pm:
                    continue
                v = [float(x) for x in pm[1].split()]
                cx, cy = sum(v[0::3]) / len(v[0::3]), sum(v[1::3]) / len(v[1::3])
                if not (area[0] <= cx < area[2] and area[1] <= cy < area[3]):
                    continue
                rt = rt_re.search(t)
                hs_ = [float(h) for h in h_re.findall(t)]
                rows.append((cx, cy, int(rt[1]) if rt else 0, max(hs_) if hs_ else 0.0))
    a = np.array(rows, np.float64).reshape(-1, 4)
    np.save(cp, a)
    return a


def estimate(B: list[dict[str, Any]], geoms: list[Any], tree: Any, hc: dict[str, Any], cfg: dict[str, Any], area: tuple[float, ...],
             raw: Path) -> dict[str, int]:
    """Estimated year for every undated building (est=True): the documented building era of its Stadtteil (OSM
    admin_level 10 boundaries, config history.estimate.zones) for its kind: tall (LoD2 height >= tall_m), flat (LoD2 flat
    roof = post-war modernism) or pitched (historic roof forms). The year is spread evenly over the era (deterministic
    per building, from its position), never shown as exact. Zones with plots: also an earlier building (p) on the plot
    from then until the war (destroyed). Dated rebuilt houses (o before the war, b after) get p = o."""
    ec = hc["estimate"]
    war = ec["destroyed"]
    for b in B:   # dated rebuilds: the earlier house stood until the war
        if "y" in b and b.get("o") and b["o"] < war <= b["y"]:
            b["p"] = b["o"]
    tr = Transformer.from_crs("EPSG:4326", cfg["crs"], always_xy=True)
    js = json.loads((raw / ec["stadtteile_file"]).read_text("utf-8"))
    zones: list[tuple[str, Any]] = []
    for el in js["elements"]:
        outer = [m["geometry"] for m in el.get("members", []) if m.get("role") == "outer" and m.get("geometry")]
        lines = [shapely.LineString([tr.transform(p["lon"], p["lat"]) for p in g]) for g in outer]
        polys = list(shapely.get_parts(shapely.polygonize(shapely.get_parts(shapely.line_merge(shapely.union_all(lines))))))
        if polys:
            zones.append((el["tags"]["name"], shapely.union_all(polys)))
    for z in ec.get("areas", []):   # named parts of a Stadtteil (Europaviertel ...): checked first
        zones.insert(0, (z["name"], shapely.Polygon(z["poly"])))
    ztree = shapely.STRtree([g for _, g in zones])
    lod = lod2_attrs(cfg, area, raw)
    # LoD2 centre -> OSM footprint: tallest part wins (height), its roof type
    roof = np.zeros(len(B), np.int32)
    hgt = np.zeros(len(B))
    if len(lod):
        li, bi = tree.query(shapely.points(lod[:, :2]), predicate="intersects")
        for j in np.argsort(lod[li, 3]):
            if lod[li[j], 3] >= hgt[bi[j]]:
                hgt[bi[j]] = lod[li[j], 3]
                roof[bi[j]] = int(lod[li[j], 2])
    n: dict[str, int] = {}
    flat = set(ec["flat_roofs"])
    for i, b in enumerate(B):
        c = geoms[i].representative_point()
        zi = [j for j in ztree.query(c) if zones[j][1].contains(c)]
        zone = zones[min(zi)][0] if zi else ""
        b["zone"] = zone   # every building (key moments focus on districts)
        if "y" in b:
            continue
        rule = ec["zones"].get(zone, ec["default"])
        h = hgt[i]
        if not h:
            try:
                h = float(re.sub(r"[^\d.]", "", b["t"].get("height", "")) or 0)
            except ValueError:
                h = 0.0
        kind = "tall" if h >= ec["tall_m"] else "flat" if roof[i] in flat else "pitched" if roof[i] else "unknown"
        k2 = "pitched" if kind == "unknown" else kind   # no LoD2 match: the district's main era
        rng = next(r for mh, r in ec["tall"] if h >= mh) if kind == "tall" else rule.get(k2) or ec["default"][k2]
        frac = int(hashlib.sha1(f"{c.x:.1f},{c.y:.1f}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
        b.update(y=int(round(rng[0] + frac * (rng[1] - rng[0]))), est=True, src="est", zone=zone, ek=kind, ap=True)
        if rule.get("plots") and kind != "tall":
            pa, pb = rule["plots"]
            frac2 = (frac * 7.31) % 1
            b["p"] = int(round(pa + frac2 * (pb - pa)))
        key = f"{zone or '-'}/{kind}"
        n[key] = n.get(key, 0) + 1
    return dict(sorted(n.items()))


if __name__ == "__main__":
    sys.exit(main())
