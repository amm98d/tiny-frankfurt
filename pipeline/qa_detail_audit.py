"""#1 detail audit: find OSM features in the pilot, crop AIC3 | Z4b | Google | B around them.

Phase 1 (default): crops -> out/qa/detail_audit/<key>_<n>.png (2x nearest, 2x2 grid) + overview.
Phase 2 (--page): page out/qa/detail_audit.html + summary PNG from the VERDICTS in qa_detail_audit_verdicts.py.
QA tool only (reads mosaics, writes PNG/HTML), no pipeline output.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pyvips
from PIL import Image, ImageDraw, ImageFont
from pyproj import Transformer
from shapely.geometry import LineString, Point, Polygon
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).parent))
import common  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out" / "qa" / "detail_audit"
COLS = ["AIC3", "Z4b", "Google", "B"]
Pt = tuple[str, float, float]  # label, x, y (EPSG:25832)


def font(n: int) -> ImageFont.ImageFont:
    for f in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(f, n)
        except OSError:
            pass
    return ImageFont.load_default()


def load_rgb(p: Path) -> np.ndarray:
    im = pyvips.Image.new_from_file(str(p))
    a = np.ndarray(buffer=im.write_to_memory(), dtype=np.uint8, shape=(im.height, im.width, im.bands))
    return a


def google_mosaic(cfg: dict[str, Any], origin: list[int], size: list[int]) -> np.ndarray:
    out = np.zeros((size[1], size[0], 3), np.uint8)
    for sq in common.district_squares(cfg, "pilot"):
        x0, y0, w, h = common.render_frame(cfg, sq)["px_window"]
        g = load_rgb(ROOT / "out" / "google" / f"{sq}.png")
        ox, oy = x0 - origin[0], y0 - origin[1]
        a, b = max(0, -ox), max(0, -oy)
        c, d = min(w, size[0] - ox), min(h, size[1] - oy)
        m = g[b:d, a:c, 3] > 0
        dst = out[oy + b:oy + d, ox + a:ox + c]
        dst[m] = g[b:d, a:c, :3][m]
    return out


class Proj:
    def __init__(self, cfg: dict[str, Any], origin: list[int]) -> None:
        self.right, self.up, _ = common.view_axes(cfg)
        self.m = common.m_per_px(cfg)
        self.ox, self.oy = cfg["grid"]["origin_x"], cfg["grid"]["origin_y"]
        self.origin = origin
        self.ll = Transformer.from_crs("EPSG:4326", cfg["crs"], always_xy=True)

    def px(self, x: float, y: float, z: float = 0.0) -> tuple[float, float]:
        p = (x - self.ox, y - self.oy, z)
        u = sum(a * b for a, b in zip(p, self.right))
        v = sum(a * b for a, b in zip(p, self.up))
        return u / self.m - self.origin[0], -v / self.m - self.origin[1]

    def utm(self, lon: float, lat: float) -> tuple[float, float]:
        return self.ll.transform(lon, lat)


def load_elements() -> list[dict[str, Any]]:
    raw = ROOT / "data" / "raw" / "osm"
    els: list[dict[str, Any]] = []
    seen: set[tuple[str, Any]] = set()
    for pat in ("osm_*.json", "street_*.json", "buildings_*.json", "audit_extra.json"):
        for p in raw.glob(pat):
            for e in json.loads(p.read_text(encoding="utf-8"))["elements"]:
                k = (e["type"], e["id"])
                if k not in seen:
                    seen.add(k)
                    els.append(e)
    return els


def where(e: dict[str, Any], pj: Proj, frac: float = 0.5) -> tuple[float, float] | None:
    """UTM point for an element: node, middle of an open way, mean of a closed way, centre."""
    if "lat" in e:
        return pj.utm(e["lon"], e["lat"])
    if "center" in e:
        return pj.utm(e["center"]["lon"], e["center"]["lat"])
    g = e.get("geometry")
    if g:
        pts = [pj.utm(q["lon"], q["lat"]) for q in g if q]
        if len(pts) > 2 and pts[0] == pts[-1]:
            return float(np.mean([q[0] for q in pts])), float(np.mean([q[1] for q in pts]))
        d = np.r_[0, np.cumsum([math.dist(a, b) for a, b in zip(pts, pts[1:])])]
        t = d[-1] * frac
        i = int(np.clip(np.searchsorted(d, t) - 1, 0, len(pts) - 2))
        f = (t - d[i]) / max(d[i + 1] - d[i], 1e-9)
        return pts[i][0] + f * (pts[i + 1][0] - pts[i][0]), pts[i][1] + f * (pts[i + 1][1] - pts[i][1])
    b = e.get("bounds")
    if b:
        return pj.utm((b["minlon"] + b["maxlon"]) / 2, (b["minlat"] + b["maxlat"]) / 2)
    return None


def length(e: dict[str, Any], pj: Proj) -> float:
    g = e.get("geometry") or []
    pts = [pj.utm(q["lon"], q["lat"]) for q in g if q]
    return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))


def area(e: dict[str, Any]) -> float:
    b = e.get("bounds")
    return 0.0 if not b else (b["maxlon"] - b["minlon"]) * (b["maxlat"] - b["minlat"])


def T(e: dict[str, Any]) -> dict[str, str]:
    return e.get("tags", {})


# key, title, predicate, crop (w, h) source px, n samples, sort key (lower first; None = spread)
FEATURES: list[tuple[str, str, Callable[[dict], bool], tuple[int, int], int, str | None]] = [
    ("eiserner_steg", "Eiserner Steg (iron truss footbridge, love locks)", lambda e: T(e).get("name") == "Eiserner Steg" and T(e).get("man_made") == "bridge", (300, 190), 1, None),
    ("alte_bruecke", "Alte Brücke (piers, tower stubs)", lambda e: T(e).get("name") == "Alte Brücke" and T(e).get("man_made") == "bridge", (300, 190), 1, None),
    ("other_bridges", "Other bridges (Holbeinsteg, Untermainbrücke, Ignatz-Bubis, Flößer)", lambda e: T(e).get("man_made") == "bridge" and T(e).get("name") in ("Holbeinsteg", "Untermainbrücke", "Ignatz-Bubis-Brücke", "Flößerbrücke"), (260, 170), 4, "big"),
    ("roemer", "Römer + Römerberg square", lambda e: T(e).get("name") == "Römerberg" and e["type"] == "relation", (240, 160), 1, None),
    ("justitia", "Justitia fountain (Gerechtigkeitsbrunnen)", lambda e: "Gerechtigkeit" in T(e).get("name", "") or "Justitia" in T(e).get("name", ""), (140, 95), 1, None),
    ("dom", "Kaiserdom", lambda e: e["id"] in (11018815, "11018815"), (240, 160), 1, None),
    ("paulskirche", "Paulskirche", lambda e: e["id"] in (11526375, "11526375") and e["type"] == "way" and "building" in T(e), (200, 140), 1, None),
    ("museums", "Museums (Museumsufer, Schirn, Hist. Museum)", lambda e: T(e).get("tourism") == "museum" and e["type"] != "node", (200, 140), 4, "big"),
    ("other_landmarks", "Other landmarks (Nikolaikirche, Leonhardskirche, Saalhof, Liebfrauen)", lambda e: any(n in T(e).get("name", "") for n in ("Nikolai", "Leonhard", "Saalhof", "Liebfrauen", "Haus Wertheim")) and "building" in T(e), (180, 120), 3, "big"),
    ("tram", "Tram tracks", lambda e: T(e).get("railway") == "tram" and "tunnel" not in T(e) and T(e).get("layer", "0") in ("0",), (150, 100), 3, "long"),
    ("crossings", "Zebra / signal crossings", lambda e: e["type"] == "node" and T(e).get("highway") == "crossing" and T(e).get("crossing") in ("zebra", "marked", "traffic_signals"), (130, 90), 3, None),
    ("markings", "Lane markings + kerbs (main roads)", lambda e: T(e).get("highway") in ("primary", "secondary") and "bridge" not in T(e) and "tunnel" not in T(e), (150, 100), 3, "long"),
    ("bike", "Bike lanes", lambda e: (T(e).get("highway") == "cycleway" or "lane" in (T(e).get("cycleway", ""), T(e).get("cycleway:right", ""), T(e).get("cycleway:both", ""))) and "bridge" not in T(e), (150, 100), 3, "long"),
    ("footpaths", "Footpaths / pedestrian streets", lambda e: (T(e).get("highway") in ("pedestrian", "path") or (T(e).get("highway") == "footway" and T(e).get("footway") is None)) and "bridge" not in T(e) and "tunnel" not in T(e) and T(e).get("layer", "0") == "0", (150, 100), 3, "long"),
    ("stops", "Tram / bus stops", lambda e: e["type"] == "node" and (T(e).get("railway") == "tram_stop" or T(e).get("highway") == "bus_stop"), (130, 90), 3, None),
    ("ubahn", "U-Bahn entrances (blue U)", lambda e: T(e).get("railway") == "subway_entrance", (120, 80), 3, None),
    ("lamps", "Street lamps", lambda e: T(e).get("highway") == "street_lamp", (110, 75), 3, None),
    ("furniture", "Benches, bins, bike racks", lambda e: e["type"] == "node" and T(e).get("amenity") in ("bench", "bicycle_parking", "waste_basket"), (110, 75), 3, None),
    ("adcolumns", "Litfaßsäulen (ad columns)", lambda e: T(e).get("advertising") == "column", (110, 75), 2, None),
    ("parking", "Parked cars / car parks", lambda e: T(e).get("amenity") == "parking" and T(e).get("parking", "surface") == "surface" and "building" not in T(e), (150, 100), 3, "big"),
    ("cafes", "Café terraces / parasols", lambda e: T(e).get("leisure") == "outdoor_seating" or (T(e).get("amenity") in ("cafe", "restaurant") and T(e).get("outdoor_seating") == "yes"), (130, 90), 3, None),
    ("fountains", "Fountains (other)", lambda e: T(e).get("amenity") == "fountain" and "Gerechtigkeit" not in T(e).get("name", ""), (120, 80), 3, None),
    ("quays", "Main embankment: quays, steps, promenade", lambda e: T(e).get("highway") == "steps" and "riverside" in T(e).get("_tag", ""), (170, 115), 3, None),
    ("ships", "Ships / piers", lambda e: T(e).get("man_made") == "pier" or T(e).get("historic") == "ship" or "boat" in T(e), (170, 115), 3, "big"),
    ("roofs", "Roofs (flat roofs: AC, solar, skylights; pitched)", lambda e: T(e).get("building") in ("office", "commercial", "retail", "apartments", "hotel", "government") and e["type"] == "way", (170, 115), 3, "big"),
    ("parks", "Parks, lawns, hedges (Nizza, Mainufer)", lambda e: T(e).get("leisure") == "park" or (T(e).get("landuse") == "grass" and "riverside" in T(e).get("_tag", "")), (190, 125), 3, "big"),
    ("trees", "Trees (rows / single)", lambda e: T(e).get("natural") == "tree_row", (150, 100), 3, "long"),
    ("allotments", "Schrebergärten", lambda e: T(e).get("landuse") == "allotments", (190, 125), 2, "big"),
    ("rail", "Railway (Main-Neckar / Südbahnhof tracks)", lambda e: T(e).get("railway") == "rail" and "bridge" not in T(e) and "tunnel" not in T(e), (170, 115), 2, "long"),
]


NOT_GROUND = {"eiserner_steg", "alte_bruecke", "other_bridges", "roemer", "dom", "paulskirche", "museums", "other_landmarks", "roofs", "ships", "justitia"}


def building_index(els: list[dict[str, Any]], pj: Proj) -> STRtree:
    polys = []
    for e in els:
        if "building" not in T(e) or T(e).get("building") in ("no", "roof", "bridge"):
            continue
        rings = [e.get("geometry")] if e["type"] == "way" else [m.get("geometry") for m in e.get("members", []) if m.get("role") == "outer"]
        for g in rings:
            if g and len(g) > 3:
                try:
                    pl = Polygon([pj.utm(q["lon"], q["lat"]) for q in g if q])
                    if pl.is_valid:
                        polys.append(pl)
                except Exception:
                    pass
    return STRtree(polys)


def seen(p: tuple[float, float], tree: STRtree, cfg: dict[str, Any]) -> bool:
    """Ground point not inside a building and no building in the 35 m towards the camera."""
    yaw = math.radians(cfg["camera"]["yaw_deg"])
    d = (math.sin(yaw), -math.cos(yaw))  # horizontal direction to the camera
    ray = LineString([p, (p[0] + 35 * d[0], p[1] + 35 * d[1])]).buffer(1.5)
    return not any(tree.geometries[i].intersects(ray) for i in tree.query(ray))


def crop(a: np.ndarray, cx: float, cy: float, w: int, h: int) -> np.ndarray:
    x0, y0 = int(round(cx - w / 2)), int(round(cy - h / 2))
    out = np.zeros((h, w, 3), np.uint8)
    H, W = a.shape[:2]
    xa, ya, xb, yb = max(0, x0), max(0, y0), min(W, x0 + w), min(H, y0 + h)
    if xb > xa and yb > ya:
        out[ya - y0:yb - y0, xa - x0:xb - x0] = a[ya:yb, xa:xb]
    return out


def grid(imgs: dict[str, np.ndarray], title: str, w: int, h: int) -> Image.Image:
    s, pad, lab = 2, 4, 22
    W, H = w * s, h * s
    g = Image.new("RGB", (2 * W + 3 * pad, 2 * (H + lab) + 3 * pad + 26), (24, 24, 28))
    d = ImageDraw.Draw(g)
    d.text((pad, 4), title, fill=(255, 255, 255), font=font(18))
    for i, k in enumerate(COLS):
        x, y = pad + (i % 2) * (W + pad), 26 + pad + (i // 2) * (H + lab + pad)
        d.text((x + 2, y + 2), k, fill=(255, 220, 120), font=font(16))
        g.paste(Image.fromarray(imgs[k]).resize((W, H), Image.NEAREST), (x, y + lab))
        cx, cy, t = x + W // 2, y + lab + H // 2, 10
        for p in ((cx, y + lab, cx, y + lab + t), (cx, y + lab + H - t, cx, y + lab + H),
                  (x, cy, x + t, cy), (x + W - t, cy, x + W, cy)):
            d.line(p, fill=(255, 40, 40), width=3)
    return g


def spread(cands: list[tuple[Pt, float]], n: int, by: str | None) -> list[Pt]:
    if by is not None:
        cands = sorted(cands, key=lambda c: -c[1])
    pts: list[Pt] = []
    for c, _ in cands:  # greedy: best first, then keep >= 120 m apart
        if all(math.dist(c[1:], q[1:]) > 120 for q in pts):
            pts.append(c)
        if len(pts) >= n:
            break
    if by is None and len(cands) > n:  # farthest-point sampling from the middle
        ctr = np.mean([c[0][1:] for c in cands], axis=0)
        pts = [min(cands, key=lambda c: math.dist(c[0][1:], ctr))[0]]
        while len(pts) < n:
            pts.append(max(cands, key=lambda c: min(math.dist(c[0][1:], q[1:]) for q in pts))[0])
    return pts


def run_crops() -> None:
    cfg = common.load_config()
    meta = json.loads((ROOT / "out" / "mosaic" / "pilot_AIC3.json").read_text())
    origin, size = meta["origin_px"], meta["size_px"]
    pj = Proj(cfg, origin)
    imgs = {k: load_rgb(ROOT / "out" / "mosaic" / f"pilot_{k}.tif") for k in ("AIC3", "Z4b", "B")}
    imgs["Google"] = google_mosaic(cfg, origin, size)
    river = Polygon(cfg["water"]["zones"]["Main"]).buffer(70)
    els = load_elements()
    for e in els:  # helper tag: near the river
        p = where(e, pj)
        if p and river.contains(Point(p)):
            e.setdefault("tags", {})["_tag"] = "riverside"
    tree = building_index(els, pj)
    OUT.mkdir(parents=True, exist_ok=True)
    found: dict[str, list[dict[str, Any]]] = {}
    for key, title, pred, (w, h), n, by in FEATURES:
        cands: list[tuple[Pt, float]] = []
        for e in els:
            try:
                ok = pred(e)
            except Exception:
                ok = False
            if not ok:
                continue
            for f in [0.5]:
                p = where(e, pj, f)
                if not p:
                    continue
                cx, cy = pj.px(*p)
                if not (w / 2 + 20 < cx < size[0] - w / 2 - 20 and h / 2 + 20 < cy < size[1] - h / 2 - 20):
                    continue
                if (imgs["Google"][int(cy), int(cx)] == 0).all():
                    continue
                if key not in NOT_GROUND and not seen(p, tree, cfg):
                    continue
                score = {"long": length(e, pj), "big": area(e)}.get(by or "", 0.0)
                cands.append(((T(e).get("name", "") or f"{e['type']}/{e['id']}", p[0], p[1]), score))
        pts = spread(cands, n, by)
        ws = (w, h)
        found[key] = []
        for i, (lab, x, y) in enumerate(pts):
            cx, cy = pj.px(x, y)
            cr = {k: crop(v, cx, cy, *ws) for k, v in imgs.items()}
            f = OUT / f"{key}_{i}.png"
            grid(cr, f"{title} - {lab}"[:70], *ws).save(f, optimize=True)
            found[key].append({"label": lab, "x": round(x, 1), "y": round(y, 1), "px": [round(cx), round(cy)], "file": f.name})
        print(f"{key:15s} cands {len(cands):5d} -> {len(pts)}")
    (OUT / "found.json").write_text(json.dumps(found, indent=1, ensure_ascii=False), encoding="utf-8")
    # overview: AIC3 at 1/4 with sample numbers
    ov = Image.fromarray(imgs["AIC3"]).resize((size[0] // 4, size[1] // 4), Image.BILINEAR)
    d = ImageDraw.Draw(ov)
    for key, lst in found.items():
        for s in lst:
            x, y = s["px"][0] / 4, s["px"][1] / 4
            d.ellipse((x - 4, y - 4, x + 4, y + 4), outline=(255, 0, 0), width=2)
            d.text((x + 5, y - 6), key[:8], fill=(255, 255, 0), font=font(11))
    ov.save(OUT / "overview.png")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--page", action="store_true", help="build HTML + summary from verdicts")
    a = ap.parse_args()
    if a.page:
        from qa_detail_audit_page import build  # noqa: E402

        build(ROOT, OUT)
    else:
        run_crops()
