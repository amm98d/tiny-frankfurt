"""Transit lines (#14): U-Bahn, S-Bahn, tram and bus lines for the viewer -> out/tiles/<district>_ui/lines.json.

Data: OSM route relations (config lines.query; one cached Overpass query, prefix "lines", area = ground seen by the map
+ lines.margin_m; busy servers are retried). Per line (ref): one direction's ways (+ the other direction only where it
runs elsewhere), merged into chains, densified, projected to MOSAIC px (09_life projection, same crop as 05_stitch).
Per vertex: flag 0 = seen, 1 = behind a building (depth map, like 09_life's occlusion mask), 2 = tunnel; slot = side-by-
side offset (half line spacings) where lines share a corridor; the viewer offsets in screen px, so bundles stay readable
at every zoom. #18e: where S-Bahn lines share a corridor they become one band (extra line "trunk", ref lines.trunk.ref,
per vertex g = index into "groups" = the S lines on that piece); the member lines drop those parts. Buses (lines.bus, own
query, prefix "buses"): same, as a bus band (lines.bus.trunk); rail lines ignore buses, a bus next to rail is put just
outside the rail bundle; night / special routes left out (config flags). Bridges sit on their deck height (depth fit). Stations = stop positions merged by name. Drawn by
web/lines.js.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import math
import re
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import requests
import shapely
from pyproj import Transformer
from shapely.geometry import LineString, Point, box
from shapely.ops import linemerge

from common import ROOT, base_args, load_config, path, resolve_squares

life = importlib.import_module("09_life")
poi = importlib.import_module("10_poi")
fetch = importlib.import_module("01_fetch_data")

MODE_ORDER = "SUTB"   # S-Bahn, U-Bahn, tram, bus: order inside a shared corridor
NAMED = {"red": "#d6001c", "green": "#00a650", "blue": "#0068b4", "yellow": "#ffcc00", "orange": "#f39200",
         "purple": "#7f3f98", "brown": "#8b5a2b", "pink": "#e5007d", "black": "#20232b", "grey": "#8c8c8c", "gray": "#8c8c8c"}


def colour(v: str | None) -> str | None:
    """OSM colour tag -> #rrggbb (hex or a few CSS names), else None."""
    if not v:
        return None
    v = v.strip().lower()
    if re.fullmatch(r"#?[0-9a-f]{6}", v):
        return "#" + v.lstrip("#")
    if re.fullmatch(r"#[0-9a-f]{3}", v):
        return "#" + "".join(c * 2 for c in v[1:])
    return NAMED.get(v)


def mode_of(tags: dict[str, str]) -> str:
    if tags.get("route") in ("bus", "trolleybus"):
        return "B"
    if re.match(r"S\d", tags.get("ref", "")):
        return "S"
    return "T" if tags.get("route") == "tram" else "U"


def natural(ref: str) -> tuple[Any, ...]:
    return tuple(int(p) if p.isdigit() else p for p in re.split(r"(\d+)", ref))


def fetch_lines(cfg: dict[str, Any], area: tuple[float, float, float, float], query: str, prefix: str = "lines") -> Path:
    """Cached Overpass answer (01_fetch_data.fetch_osm: mirrors in order), retried in rounds (servers often busy)."""
    from osm_ground import find_osm
    lc = cfg["lines"]
    fcfg = {**cfg, "osm": {**cfg["osm"], "lines_query": query}}
    for i in range(lc["retries"]):
        try:
            with requests.Session() as s:
                fetch.fetch_osm(s, fcfg, area, False, "lines_query", prefix)
            break
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"  overpass round {i + 1}: {e}")
            if i == lc["retries"] - 1:
                raise
            time.sleep(lc["retry_wait_s"])
    return find_osm(path(cfg, "raw") / "osm", area, prefix)


def bus_kept(bc: dict[str, Any], t: dict[str, str]) -> bool:
    """Bus route in the shown set: network in bus.networks; night / special routes only if their flag is on."""
    if bc["networks"] and t.get("network") not in bc["networks"]:
        return False
    if not bc["night"] and (re.match(bc["night_ref"], t.get("ref", "")) or t.get("by_night") in ("yes", "only")):
        return False
    if not bc["special"] and any(t.get(k) in v for k, v in bc["special_tags"].items()):
        return False
    return True


def parse(src: Path, crs: str) -> dict[str, Any]:
    """Overpass answer -> routes [{id, tags, ways: [(way id, LineString)], stops: [node id]}], route_master tags by
    member route id, member way tags, stop nodes (xy + tags)."""
    tr = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    routes, masters, wtags, nodes = [], {}, {}, {}
    for e in json.loads(src.read_text("utf-8"))["elements"]:
        t = e.get("tags", {})
        if e["type"] == "way":
            wtags[e["id"]] = t
        elif e["type"] == "node":
            nodes.setdefault(e["id"], {}).update(t)
        elif t.get("type") == "route_master":
            for m in e.get("members", []):
                masters[m["ref"]] = t
        elif e["type"] == "relation":
            ways, stops = [], []
            for m in e.get("members", []):
                if m["type"] == "way" and m.get("role", "") in ("", "forward", "backward"):
                    g = [q for q in (m.get("geometry") or []) if q]
                    if len(g) >= 2:
                        x, y = tr.transform([q["lon"] for q in g], [q["lat"] for q in g])
                        ways.append((m["ref"], LineString(np.c_[x, y])))
                elif m["type"] == "node" and m.get("role", "").startswith("stop") and "lat" in m:
                    stops.append(m["ref"])
                    nodes.setdefault(m["ref"], {})["xy"] = tr.transform(m["lon"], m["lat"])
            routes.append({"id": e["id"], "tags": t, "ways": ways, "stops": stops})
    return {"routes": routes, "masters": masters, "wtags": wtags, "nodes": nodes}


def termini(t: dict[str, str]) -> tuple[str, str]:
    if t.get("from") and t.get("to"):
        return t["from"], t["to"]
    parts = [p.strip() for p in t.get("name", "").split(":", 1)[-1].split("=>")]
    return (parts[0], parts[-1]) if len(parts) >= 2 else ("", "")


def line_pieces(lc: dict[str, Any], routes: list[dict[str, Any]], ext: Any) -> list[tuple[int, LineString]]:
    """One direction's ways (the longest route in the area) + the other routes' ways only where they run elsewhere
    (both directions of a line = one stroke)."""
    def ways(r: dict[str, Any]) -> list[tuple[int, LineString]]:
        seen, out = set(), []
        for wid, g in r["ways"]:
            if wid not in seen:
                seen.add(wid)
                out.extend((wid, x) for x in life.lines_of(g.intersection(ext)))
        return out

    rs = sorted(routes, key=lambda r: -sum(g.length for _, g in ways(r)))
    base = ways(rs[0])
    have = shapely.union_all([g for _, g in base]) if base else LineString()
    for r in rs[1:]:
        for wid, g in ways(r):
            for x in life.lines_of(g.difference(have.buffer(lc["other_dir_m"]))):
                if x.length >= 2 * lc["other_dir_m"]:
                    base.append((wid, x))
                    have = have.union(x)
    return base


def runs(a: list[Any] | np.ndarray) -> list[tuple[Any, int, int]]:
    """(value, start, end) runs of equal values (end exclusive)."""
    out, s = [], 0
    for i in range(1, len(a) + 1):
        if i == len(a) or a[i] != a[s]:
            out.append((a[s], s, i))
            s = i
    return out


def clean_hidden(h: np.ndarray, cum: np.ndarray, lc: dict[str, Any]) -> np.ndarray:
    """Short seen gaps inside hidden runs -> hidden; then short hidden runs -> seen (metres along the chain)."""
    h = h.copy()
    for lim, val in ((lc["seen_min_m"], 0), (lc["hidden_min_m"], 1)):
        rr = runs(h)
        for k, (v, s, e) in enumerate(rr):
            inner = 0 < k < len(rr) - 1 or val == 1
            if v == val and inner and cum[e - 1] - cum[s] < lim:
                h[s:e] = 1 - val
    return h


def median(a: np.ndarray, n: int) -> np.ndarray:
    if n <= 1 or len(a) < 3:
        return a
    k = n // 2
    return np.median(np.lib.stride_tricks.sliding_window_view(np.pad(a, k, mode="edge"), 2 * k + 1), axis=1)


def tangent(g: LineString, d: np.ndarray) -> np.ndarray:
    """Unit direction of line g at distances d (metres along it)."""
    a = shapely.get_coordinates(shapely.line_interpolate_point(g, np.clip(d - 2, 0, g.length)))
    b = shapely.get_coordinates(shapely.line_interpolate_point(g, np.clip(d + 2, 0, g.length)))
    v = b - a
    return v / np.maximum(np.hypot(v[:, 0], v[:, 1]), 1e-9)[:, None]


def build_lines(cfg: dict[str, Any], osm: dict[str, Any], ext: Any) -> list[dict[str, Any]]:
    """Routes grouped by (mode, ref), sorted S, U, tram, then by number."""
    lc, bc = cfg["lines"], cfg["lines"]["bus"]
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in osm["routes"]:
        ref, m = r["tags"].get("ref", ""), mode_of(r["tags"])
        if ref and ref not in lc["skip_refs"] and (m != "B" or bus_kept(bc, r["tags"])):
            groups.setdefault((m, ref), []).append(r)
    lines = []
    for mode, ref in sorted(groups, key=lambda k: (MODE_ORDER.index(k[0]), natural(k[1]))):
        rs = groups[(mode, ref)]
        pieces = [(wid, g) for wid, g in line_pieces(lc, rs, ext) if g.length > 1]
        chains = [c for c in life.lines_of(linemerge([g for _, g in pieces])) if c.length >= lc["min_len_m"]] if pieces else []
        if not chains:
            continue
        t0 = max(rs, key=lambda r: len(r["ways"]))["tags"]
        cands = [t0.get("colour"), *(osm["masters"].get(r["id"], {}).get("colour") for r in rs), lc["colour_fallback"].get(ref)]
        col = next((c for c in map(colour, cands) if c), lc["modes"][mode]["colour"])
        chip = col
        if mode == "B":   # buses: one quiet map colour; the tip chip by ref prefix (Metrobus / Expressbus)
            col = lc["modes"]["B"]["colour"]
            chip = next((v for k, v in bc["chip_prefix"].items() if ref.startswith(k)), col)
        a, b = termini(t0)
        lines.append({"mode": mode, "ref": ref, "colour": col, "chip": chip, "from": a, "to": b, "pieces": pieces, "chains": chains,
                      "stops": {n for r in rs for n in r["stops"]}})
    return lines


def densify(cfg: dict[str, Any], lines: list[dict[str, Any]], osm: dict[str, Any], pr: Any, hm: np.ndarray) -> list[dict[str, Any]]:
    """Chains -> vertices every lines.densify_m: world xy, z (bridge decks: depth fit, smoothed), tunnel flag."""
    lc, dz = cfg["lines"], cfg["life"]["deck"]
    zc = np.arange(0.0, dz["z_max"] + 1e-6, dz["z_step"])
    deck_z: dict[int, float] = {}
    out = []
    for li, L in enumerate(lines):
        tree = shapely.STRtree([g for _, g in L["pieces"]])
        for c in L["chains"]:
            d = np.linspace(0, c.length, max(2, math.ceil(c.length / lc["densify_m"]) + 1))
            xy = shapely.get_coordinates(shapely.line_interpolate_point(c, d))
            near = tree.query_nearest(shapely.points(xy), all_matches=False)[1]
            tn, z = np.zeros(len(d), bool), np.zeros(len(d))
            for i, pi in enumerate(near):
                wid, g = L["pieces"][pi]
                t = osm["wtags"].get(wid, {})
                if life.underground(t):
                    tn[i] = True
                elif life.is_bridge(t):
                    if wid not in deck_z:
                        zz, cost = life.surface_z(pr, hm, life.sample_pts(g, dz["sample_m"]), zc)
                        deck_z[wid] = zz if cost < 2.0 and zz > 0.4 else 0.0
                    z[i] = deck_z[wid]
            if z.any():
                k = max(1, int(dz["smooth_m"] / lc["densify_m"]))
                z = np.convolve(np.pad(z, k, mode="edge"), np.ones(2 * k + 1) / (2 * k + 1), "valid")
            out.append({"li": li, "xy": xy, "z": z, "tn": tn, "cum": d, "line": c})
    print(f"  {sum(len(v['xy']) for v in out)} vertices, {len(deck_z)} bridge ways ({sum(z > 0 for z in deck_z.values())} with a deck found)")
    return out


def corridors(lc: dict[str, Any], V: list[dict[str, Any]], modes: list[str], groups: list[tuple[int, ...]]) -> None:
    """v['slot'] per vertex: position inside the bundle of lines sharing the corridor (0 = alone / middle). Lines in a
    bundle are ordered S, U, tram + number; the side follows the first line's direction, so lines running the other way
    get the sign flipped (the viewer offsets to the left of each line's own direction).
    #18e S trunk: v['part'] per vertex 0 = own, 1 = drawn as the trunk band (this line is the group's first S line),
    2 = left out (another S line draws the band); v['grp'] = index into groups (S lines sharing, by line index).
    In the slot order all S lines of a bundle count as one (the band). Buses: the same as a bus band (lines.bus.trunk);
    rail lines ignore buses; a bus beside rail lines gets the slot just outside their bundle (lines.bus.beside_rail)."""
    bc = lc["bus"]
    TM = {"S": lc["trunk"]["enabled"], "B": bc["trunk"]["enabled"]}
    TR = {i: m for i, m in enumerate(modes) if TM.get(m)}   # line -> its trunk mode
    bus = {i for i, m in enumerate(modes) if m == "B"}
    gi_ = {g: k for k, g in enumerate(groups)}
    ctree = shapely.STRtree([v["line"] for v in V])
    for v in V:
        li, xy = v["li"], v["xy"]
        tl = tangent(v["line"], v["cum"])
        pts = shapely.points(xy)
        pi, ci = ctree.query(pts, predicate="dwithin", distance=lc["corridor_m"])
        cand: list[dict[int, float]] = [{} for _ in xy]   # other line -> its direction vs ours (+1 / -1)
        other = np.array([V[c]["li"] for c in ci], int)
        keep = other != li
        pi, ci, other = pi[keep], ci[keep], other[keep]
        for c in np.unique(ci):
            sel = ci == c
            g = V[c]["line"]
            cos = np.sum(tangent(g, shapely.line_locate_point(g, pts[pi[sel]])) * tl[pi[sel]], axis=1)
            for p_, o_, cs in zip(pi[sel], other[sel], cos):
                if abs(cs) >= lc["corridor_cos"]:
                    cand[p_][int(o_)] = 1.0 if cs >= 0 else -1.0
        slot = np.zeros(len(xy))
        part, grp = np.zeros(len(xy), int), np.zeros(len(xy), int)
        for i, cd in enumerate(cand):
            if li in bus:   # bus: rail lines only shift it outside their bundle
                rail = {o: d for o, d in cd.items() if o not in bus}
                cd = {o: d for o, d in cd.items() if o in bus}
                if rail and bc["beside_rail"]:
                    reps = {o for o in rail if o not in TR} | {min(o for o in rail if TR.get(o) == m) for m in {TR[o] for o in rail if o in TR}}
                    slot[i] = (len(reps) + 1) / 2
            else:
                cd = {o: d for o, d in cd.items() if o not in bus}
            tm = TR.get(li)
            sm = sorted(o for o in cd if tm and TR.get(o) == tm)
            if sm:
                g = tuple(sorted([li, *sm]))
                part[i] = 1 if g[0] == li else 2
                if g not in gi_:
                    gi_[g] = len(groups)
                    groups.append(g)
                grp[i] = gi_[g]
            if cd and li not in bus:
                rep = {m: min([o for o in cd if TR.get(o) == m] + ([li] if TR.get(li) == m else [])) for m in {TR[o] for o in cd if o in TR}}
                mem = {o: d for o, d in cd.items() if o not in TR or o == rep[TR[o]]}
                S = sorted([li, *(o for o in mem if o != li)])   # line index order = (mode, ref) order; S lines = one band
                slot[i] = (1.0 if S[0] == li else mem[S[0]]) * (S.index(li) - (len(S) - 1) / 2)
        v["slot"] = median(slot, lc["smooth_n"])
        if part.any():   # short flickers (metres along the chain) -> like the neighbours
            tm = lc["trunk"]["min_m"]
            skip = clean_hidden((part == 2).astype(int), v["cum"], {"seen_min_m": tm, "hidden_min_m": tm})
            band = clean_hidden((part == 1).astype(int), v["cum"], {"seen_min_m": tm, "hidden_min_m": tm})
            part = np.where(skip == 1, 2, np.where(band == 1, 1, 0))
            for i in np.flatnonzero((part == 1) & (grp == 0)):   # filled in: take the nearest real group
                j = np.flatnonzero(grp)
                grp[i] = grp[j[np.argmin(np.abs(j - i))]] if len(j) else 0
        v["part"], v["grp"] = part, grp


def to_px(cfg: dict[str, Any], v: dict[str, Any], pr: Any, hm: np.ndarray, clip: Any, keep: np.ndarray,
          grp: np.ndarray | None = None) -> list[dict[str, Any]]:
    """One densified chain -> viewer chains {p: [x0, y0, ...] map px, f: flag per vertex, o: 2 x slot per vertex
    (+ g: group per vertex when grp is given)}. Flag / slot of vertex i hold for the segment i -> i+1. Only vertices
    in keep, clipped to the map (+ pad), simplified per run."""
    lc, mc = cfg["lines"], cfg["life"]["mask"]
    px = pr.img(v["xy"], v["z"])
    probes = [(0, 0)] + [(dx * r, dy * r) for r in lc["hidden_probe_px"] if r for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))]
    hid = np.ones(len(px), bool)
    for dx, dy in probes:   # behind something taller than z + mask threshold (all probes covered)
        h = np.nan_to_num(life.lookup(hm, px + np.array([dx, dy])), nan=-np.inf)
        hid &= h > v["z"] + mc["z_min_m"]
    hid = clean_hidden(hid.astype(int), v["cum"], lc)
    flag = np.where(v["tn"], 2, hid)
    g = (grp if grp is not None else np.zeros(len(px), int)).tolist()
    attr = list(zip(flag.tolist(), np.rint(v["slot"] * 2).astype(int).tolist(), g))
    inside = shapely.contains_xy(clip, px[:, 0], px[:, 1]) & keep
    out = []
    for val, s, e in runs(inside.tolist()):
        if not val:
            continue
        s, e = max(0, s - 1), min(len(px), e + 1)   # one vertex past the clip on each side
        if e - s < 2:
            continue
        a = attr[s:e]
        a[-1] = a[-2]
        P: list[np.ndarray] = []
        A: list[tuple[int, int, int]] = []
        for at, rs, re_ in runs(a):
            seg = px[s + rs: s + min(re_ + 1, e - s)]   # run + the next run's first vertex (shared)
            if len(seg) >= 2:
                seg = np.array(LineString(seg).simplify(lc["simplify_px"]).coords)
            pts = seg[:-1] if re_ < len(a) else seg   # the shared end vertex belongs to the next run
            if P and len(pts) and np.allclose(P[-1], pts[0]):
                pts = pts[1:]
            P.extend(pts)
            A.extend([at] * len(pts))
        if len(P) >= 2:
            c = {"p": np.round(np.array(P), 1).ravel().tolist(), "f": [q[0] for q in A], "o": [q[1] for q in A]}
            if grp is not None:
                c["g"] = [q[2] for q in A]
            out.append(c)
    return out


def stations(lc: dict[str, Any], lines: list[dict[str, Any]], refs: list[str], osm: dict[str, Any], pr: Any, ext: Any, clip: Any) -> list[dict[str, Any]]:
    """Stop positions of the shown lines, merged by name (within lines.station_merge_m) -> {n, x, y, l: [refs]}."""
    by_name: dict[str, list[tuple[np.ndarray, str]]] = {}
    for L in lines:
        if L["ref"] not in refs or (L["mode"] == "B" and not lc["bus"]["stations"]):
            continue
        for nid in L["stops"]:
            nd = osm["nodes"].get(nid, {})
            if "xy" in nd and nd.get("name") and ext.contains(Point(nd["xy"])):
                by_name.setdefault(nd["name"], []).append((np.array(nd["xy"]), L["ref"]))
    out = []
    for name, st in sorted(by_name.items()):
        groups: list[list[tuple[np.ndarray, str]]] = []
        for q in st:
            g = next((g for g in groups if np.hypot(*(g[0][0] - q[0])) < lc["station_merge_m"]), None)
            if g is None:
                groups.append([q])
            else:
                g.append(q)
        for g in groups:
            p = pr.img(np.mean([q[0] for q in g], axis=0)[None])[0]
            if clip.contains(Point(p)):
                out.append({"n": name, "x": round(float(p[0]), 1), "y": round(float(p[1]), 1), "l": sorted({q[1] for q in g}, key=refs.index)})
    return out


def main() -> int:
    args = base_args(__doc__.splitlines()[0]).parse_args()
    if not args.district:
        print("14_lines needs --district (lines are per district mosaic)")
        return 1
    cfg = load_config()
    lc = cfg["lines"]
    squares = resolve_squares(cfg, args)
    crop = poi.mosaic_crop(cfg, args.district)
    if not crop:
        print(f"need {args.district} mosaics with one common crop (05_stitch.py)")
        return 1
    origin, size = crop
    W, H = size
    out_json = path(cfg, "tiles") / f"{args.district}_ui" / "lines.json"
    pr = life.Proj(cfg, origin)
    corners = pr.world(np.array([[0, 0], [W, 0], [W, H], [0, H]], float))
    m = lc["margin_m"]
    area = (corners[:, 0].min() - m, corners[:, 1].min() - m, corners[:, 0].max() + m, corners[:, 1].max() + m)
    src = fetch_lines(cfg, area, lc["query"])
    bsrc = fetch_lines(cfg, area, lc["bus"]["query"], "buses") if lc["bus"]["enabled"] else None
    srcs = [src] + ([bsrc] if bsrc else [])
    key = hashlib.sha1(json.dumps([lc, cfg["life"]["mask"], cfg["life"]["deck"], cfg["ui"]["colours"], cfg["ui"]["fonts"], origin, size, [p.name for p in srcs]],
                                  sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    depth = [p for s in squares for p in (ROOT / "out" / "google" / f"{s}_depth.exr", path(cfg, "render") / f"{s}.exr") if p.exists()]
    newest = max(p.stat().st_mtime for p in [*srcs, *depth, Path(__file__)])
    if out_json.exists() and not args.force and out_json.stat().st_mtime > newest and json.loads(out_json.read_text("utf-8")).get("key") == key:
        print(f"skip {out_json} (up to date)")
        return 0
    hm, used = life.height_map(cfg, squares, origin, size)
    print(f"{args.district}: mosaic {W}x{H} px, heights from {len(used)} depth files, OSM {', '.join(p.name for p in srcs)}")
    osm = parse(src, cfg["crs"])
    if bsrc:
        ob = parse(bsrc, cfg["crs"])
        osm["routes"] += ob["routes"]
        for k in ("masters", "wtags"):
            osm[k].update(ob[k])
        for nid, t in ob["nodes"].items():
            osm["nodes"].setdefault(nid, {}).update(t)
    ext = box(*area)
    clip = box(-lc["pad_px"], -lc["pad_px"], W + lc["pad_px"], H + lc["pad_px"])
    lines = build_lines(cfg, osm, ext)
    print(f"  {len(lines)} lines: {' '.join(L['ref'] for L in lines)}")
    V = densify(cfg, lines, osm, pr, hm)
    groups: list[tuple[int, ...]] = [()]   # index 0 = no group
    corridors(lc, V, [L["mode"] for L in lines], groups)
    out_lines = []
    for li, L in enumerate(lines):
        ch = [c for v in V if v["li"] == li for c in to_px(cfg, v, pr, hm, clip, v["part"] == 0)]
        on_band = any((v["part"] > 0).any() for v in V if v["li"] == li)   # S lines only on the band: kept (tip / stations), no chains
        if ch or on_band:
            o = {"ref": L["ref"], "mode": L["mode"], "colour": L["colour"], "from": L["from"], "to": L["to"], "chains": ch}
            if L["chip"] != L["colour"]:
                o["chip"] = L["chip"]
            out_lines.append(o)
    refs = [L["ref"] for L in lines]   # station order; the trunk band stands for its S lines
    for m, tc, col in (("S", lc["trunk"], lc["trunk"].get("colour")), ("B", lc["bus"]["trunk"], lc["modes"]["B"]["colour"])):
        trunk = [c for v in V if lines[v["li"]]["mode"] == m for c in to_px(cfg, v, pr, hm, clip, v["part"] == 1, v["grp"])] if tc["enabled"] else []
        if trunk:   # after the mode's own lines
            at = max((k + 1 for k, L in enumerate(out_lines) if MODE_ORDER.index(L["mode"]) <= MODE_ORDER.index(m)), default=0)
            out_lines.insert(at, {"ref": tc["ref"], "mode": m, "colour": col, "trunk": True, "from": "", "to": "", "chains": trunk})
    st = stations(lc, lines, refs, osm, pr, ext, clip)
    data = {"v": 2, "key": key, "groups": [[lines[i]["ref"] for i in g] for g in groups], "district": args.district, "size": size, "origin_px": origin,
            "modes": {k: v["name"] for k, v in lc["modes"].items()}, "lines": out_lines, "stations": st,
            "ui": {**lc["ui"], "colours": cfg["ui"]["colours"], "fonts": cfg["ui"]["fonts"]}}
    out_json.parent.mkdir(parents=True, exist_ok=True)
    txt = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    out_json.write_text(txt, "utf-8")
    nv = sum(len(c["f"]) for L in out_lines for c in L["chains"])
    print(f"  {len(out_lines)} lines, {sum(len(L['chains']) for L in out_lines)} chains, {nv} vertices, {len(st)} stations -> {out_json} ({len(txt) / 1024:.0f} KB)")
    for L in out_lines:
        if not L["chains"]:
            print(f"   {L['ref']:4s} {L['colour']}  only on the band  {L['from']} - {L['to']}")
            continue
        f = np.concatenate([c["f"] for c in L["chains"]])
        o = np.concatenate([c["o"] for c in L["chains"]])
        print(f"   {L['ref']:4s} {L['colour']}  seen {np.mean(f == 0) * 100:3.0f} %  behind {np.mean(f == 1) * 100:3.0f} %  tunnel {np.mean(f == 2) * 100:3.0f} %"
              f"  bundled {np.mean(o != 0) * 100:3.0f} %  {L['from']} - {L['to']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
