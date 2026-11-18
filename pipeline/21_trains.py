"""#28 trains at the Hauptbahnhof: OSM tracks + platforms -> out/tiles/<district>_trains/trains.json for web/life.js.

From the cached OSM ground file (data/raw/osm, 01_fetch_data): a graph of the above-ground railway=rail tracks (OSM node
ids), the track next to each upper-hall platform edge (config trains.platforms), its buffer stop (dead end going east), and
for each platform the shortest turn-limited route (heading change <= trains.max_turn_deg per node: trains cannot zig-zag
through a switch) to each main-line exit at the district's map edge, grouped into trains.directions. Routes are written in
map (mosaic) px from the stop point outwards, lifted onto bridge decks (deck height from the Google depth, like 09_life),
with the switches / crossings they pass (index + metres from the stop) so the viewer's timetable never sends two trains
over one switch at once. The timetable itself is made in the browser (one constant daytime-peak rate, config trains). --qa draws the
routes + platform numbers on the mosaic: out/qa/trains_routes.png. Config: trains (config/project.yaml).
"""
from __future__ import annotations

import hashlib
import heapq
import importlib.util
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw
from shapely.geometry import LineString, Point, Polygon

from common import ROOT, base_args, load_config, path, resolve_squares, square_bbox, union_bbox
from osm_ground import Osm, find_osm, load_osm

_spec = importlib.util.spec_from_file_location("life09", Path(__file__).with_name("09_life.py"))
life09 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(life09)


class Graph:
    """Undirected track graph: node id -> world xy, neighbours; segment -> OSM way."""

    def __init__(self, osm: Osm) -> None:
        self.P: dict[int, np.ndarray] = {}
        self.adj: dict[int, set[int]] = defaultdict(set)
        self.way: dict[tuple[int, int], Any] = {}
        self.fwd: dict[tuple[int, int], bool] = {}   # segment (a, b) runs in the OSM way's direction
        for w in osm.ways:
            if w.tags.get("railway") != "rail" or life09.underground(w.tags):
                continue
            for i, n in enumerate(w.nodes):
                self.P[n] = w.xy[i]
            for a, b in zip(w.nodes, w.nodes[1:]):
                if a != b:
                    self.adj[a].add(b)
                    self.adj[b].add(a)
                    self.way[(a, b)] = self.way[(b, a)] = w
                    self.fwd[(a, b)], self.fwd[(b, a)] = True, False
        segs = [(a, b) for (a, b) in self.way if a < b]
        self.segs = segs
        self.S = np.array([[*self.P[a], *self.P[b]] for a, b in segs])

    def turn_ok(self, u: int, v: int, w: int, max_deg: float) -> bool:
        d1, d2 = self.P[v] - self.P[u], self.P[w] - self.P[v]
        c = float(d1 @ d2) / (np.linalg.norm(d1) * np.linalg.norm(d2) + 1e-9)
        return c > math.cos(math.radians(max_deg))

    def nearest(self, p: np.ndarray) -> tuple[tuple[int, int], float]:
        a, b = self.S[:, :2], self.S[:, 2:]
        ab = b - a
        t = np.clip(((p - a) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-9), 0, 1)
        d = np.hypot(*(a + ab * t[:, None] - p).T)
        i = int(d.argmin())
        return self.segs[i], float(d[i])


def platform_tracks(cfg: dict[str, Any], osm: Osm, g: Graph) -> list[dict[str, Any]]:
    """Per platform edge: buffer stop node, first node west of it (heading out), usable length (buffer -> west end of the edge)."""
    tc = cfg["trains"]
    x0, y0, x1, y1 = tc["station_box"]
    edges = {}
    for w in osm.ways:
        t = w.tags
        if t.get("railway") == "platform_edge" and t.get("ref") in tc["platforms"] and not life09.underground(t):
            c = w.xy.mean(0)
            if x0 < c[0] < x1 and y0 < c[1] < y1:
                edges[t["ref"]] = w
    out = []
    for ref in tc["platforms"]:
        e = edges.get(ref)
        if e is None:
            print(f"  platform {ref}: no platform edge in OSM, skipped")
            continue
        (a, b), d = g.nearest(e.xy[len(e.xy) // 2])
        if d > tc["track_m"]:
            print(f"  platform {ref}: no track within {tc['track_m']} m ({d:.1f}), skipped")
            continue
        u, v = (a, b) if g.P[b][0] > g.P[a][0] else (b, a)   # walk east (the hall end) to the buffer stop
        seen = {u}
        while True:
            nx = [w for w in g.adj[v] if w != u and g.turn_ok(u, v, w, tc["max_turn_deg"])]
            if not nx or v in seen:
                break
            seen.add(v)
            u, v = v, max(nx, key=lambda n: g.P[n][0])
        line_e = LineString(e.xy)
        west = e.xy[np.argmin(e.xy[:, 0])]
        out.append({"ref": ref, "buf": v, "next": u, "edge": line_e, "west": west})
    return out


def against(g: Graph, a: int, b: int) -> bool:
    """A train running a -> b goes against the track's OSM railway:preferred_direction (double track: keep right)."""
    pd = g.way[(a, b)].tags.get("railway:preferred_direction")
    return (pd == "forward" and not g.fwd[(a, b)]) or (pd == "backward" and g.fwd[(a, b)])


def routes_from(g: Graph, start: tuple[int, int], targets: dict[int, str], tc: dict[str, Any], inbound: bool) -> dict[int, tuple[float, list[int]]]:
    """Dijkstra on directed segments (turn-limited) from start = (buffer, next) to every reachable target node. inbound:
    the train runs the route backwards (towards the buffer), so the running direction checked against the track is z -> y."""
    dist = {start: 0.0}
    prev: dict[tuple[int, int], tuple[int, int] | None] = {start: None}
    pq = [(0.0, start)]
    best: dict[int, tuple[float, tuple[int, int]]] = {}
    while pq:
        dd, st = heapq.heappop(pq)
        if dist.get(st) != dd or dd > tc["max_route_m"] * tc["yard_cost"]:
            continue
        x, y = st
        if y in targets and y not in best:
            best[y] = (dd, st)
        for z in g.adj[y]:
            if z == x or not g.turn_ok(x, y, z, tc["max_turn_deg"]):
                continue
            w = g.way[(y, z)]
            c = float(np.linalg.norm(g.P[z] - g.P[y])) * (tc["yard_cost"] if w.tags.get("service") == "yard" else 1)
            if against(g, z, y) if inbound else against(g, y, z):
                c *= tc["against_cost"]
            nd = dd + c
            if nd < dist.get((y, z), math.inf):
                dist[(y, z)], prev[(y, z)] = nd, st
                heapq.heappush(pq, (nd, (y, z)))
    out = {}
    for node, (cost, st) in best.items():
        seq, s = [], st
        while s is not None:
            seq.append(s[1])
            last = s
            s = prev[s]
        seq.append(last[0])
        out[node] = (cost, seq[::-1])
    return out


def deck_heights(cfg: dict[str, Any], squares: list[str], origin: list[int], b: Any, bridges: list[Any]) -> list[tuple[Polygon, float]]:
    """Rail bridge decks on the routes: deck z where the Google depth agrees (09_life surface_z), on a crop around them."""
    if not bridges:
        return []
    lc = cfg["life"]
    d = lc["deck"]
    polys = [LineString(w.xy).buffer(cfg["trains"]["wid_m"] + lc["mask"]["deck_pad_m"], cap_style="flat") for w in bridges]
    corners = np.concatenate([b.pr.img(np.array(p.exterior.coords), 0) for p in polys] + [b.pr.img(np.array(p.exterior.coords), d["z_max"]) for p in polys])
    lo, hi = np.floor(corners.min(0)).astype(int) - 8, np.ceil(corners.max(0)).astype(int) + 8
    sub_origin = [origin[0] + int(lo[0]), origin[1] + int(lo[1])]
    hm, used = life09.height_map(cfg, squares, sub_origin, [int(hi[0] - lo[0]), int(hi[1] - lo[1])])
    pr = life09.Proj(cfg, sub_origin)
    zc = np.arange(0.0, d["z_max"] + 1e-6, d["z_step"])
    out = []
    for p in polys:
        z, cost = life09.surface_z(pr, hm, life09.sample_pts(p, d["sample_m"]), zc)
        if cost < 2.0 and z > 0.4:
            out.append((p, z))
    print(f"  {len(out)}/{len(polys)} rail bridge decks from {len(used)} depth files, z {', '.join(f'{z:.1f}' for _, z in out[:8])}")
    return out


def train_mask(cfg: dict[str, Any], squares: list[str], origin: list[int], size: list[int], b: Any, routes: list[dict[str, Any]],
               out_dir: Path) -> dict[str, Any]:
    """Own occlusion mask for trains (1-bit chunks tmask_<cx>_<cy>.png, life's chunk grid): px where something stands more than
    trains.mask_z_m above the ground (deck + that on rail bridges). Taller than a train: the hall roof, buildings, road
    bridges hide it; platform roofs and the trains painted into the map (both ~4-6 m) do not (life's 2.5 m mask hid
    every train next to the hall)."""
    lc, tc = cfg["life"], cfg["trains"]
    cp = lc["mask"]["chunk_px"]
    W, H = size
    allp = np.concatenate([np.array(r["pts"]).reshape(-1, 2) for r in routes])
    pad = 80
    cx0, cy0 = (np.maximum(0, np.floor((allp.min(0) - pad) / cp))).astype(int)
    cx1, cy1 = (np.minimum([(W - 1) // cp, (H - 1) // cp], np.floor((allp.max(0) + pad) / cp))).astype(int)
    x0, y0 = int(cx0 * cp), int(cy0 * cp)
    w, h = int(min(W, (cx1 + 1) * cp) - x0), int(min(H, (cy1 + 1) * cp) - y0)
    hm, used = life09.height_map(cfg, squares, [origin[0] + x0, origin[1] + y0], [w, h])
    thr = Image.new("F", (w, h), tc["mask_z_m"])
    dr = ImageDraw.Draw(thr)
    for poly, z in sorted(b.decks, key=lambda d: d[1]):
        for ring in b.to_img_poly(poly, z):
            dr.polygon([(x - 0.5 - x0, y - 0.5 - y0) for x, y in np.array(ring).reshape(-1, 2)], fill=z + tc["mask_z_m"])
    mask = hm > np.asarray(thr)
    if lc["mask"]["open_px"]:
        mask = life09.morph(life09.morph(mask, lc["mask"]["open_px"], False), lc["mask"]["open_px"], True)
    full = np.zeros((min(H, (cy1 + 1) * cp), min(W, (cx1 + 1) * cp)), bool)
    full[y0:y0 + h, x0:x0 + w] = mask
    chunks = [c for c in life09.write_chunks(full, out_dir, "tmask", cp) if cx0 <= c[0] <= cx1 and cy0 <= c[1] <= cy1]
    print(f"  train mask: {mask.mean() * 100:.1f} % hidden over {w}x{h} px ({len(used)} depth files), {len(chunks)} chunks")
    return {"chunk": cp, "chunks": chunks}


def qa_png(cfg: dict[str, Any], district: str, data: dict[str, Any]) -> Path:
    import pyvips
    tif = path(cfg, "mosaic") / f"{district}_{cfg['deploy']['styles'][0]}.tif"
    allp = np.concatenate([np.array(r["pts"]).reshape(-1, 2) for r in data["routes"]])
    x0, y0 = np.floor(allp.min(0)).astype(int) - 40
    x1, y1 = np.ceil(allp.max(0)).astype(int) + 40
    x0, y0 = max(0, x0), max(0, y0)
    full = pyvips.Image.new_from_file(str(tif))
    x1, y1 = min(full.width, x1), min(full.height, y1)
    im = Image.fromarray(np.asarray(full.crop(x0, y0, x1 - x0, y1 - y0).numpy())[:, :, :3]).convert("RGB")
    lifed = path(cfg, "tiles") / f"{district}_life"
    lj = json.loads((lifed / "life.json").read_text("utf-8"))
    cp = lj["mask"]["chunk"]
    tint = Image.new("RGBA", im.size, (0, 0, 0, 0))
    for cx, cy in lj["mask"]["chunks"]:
        if (cx + 1) * cp < x0 or cx * cp > x1 or (cy + 1) * cp < y0 or cy * cp > y1:
            continue
        mk = Image.open(lifed / f"mask_{cx}_{cy}.png").convert("RGBA").getchannel("A")
        tint.paste(Image.new("RGBA", mk.size, (255, 0, 160, 90)), (cx * cp - x0, cy * cp - y0), mk)
    im = Image.alpha_composite(im.convert("RGBA"), tint)
    dr = ImageDraw.Draw(im)
    cols = {"sw": (0, 200, 255), "w": (255, 220, 0), "nw": (80, 255, 80), "south": (255, 120, 0)}
    for r in data["routes"]:
        p = (np.array(r["pts"]).reshape(-1, 2) - [x0, y0]).ravel().tolist()
        dr.line(p, fill=cols.get(data["dirs"][r["dir"]]["key"], (255, 255, 255)), width=2)
    for pf in data["platforms"]:
        x, y = pf["stop"]
        dr.ellipse([x - x0 - 4, y - y0 - 4, x - x0 + 4, y - y0 + 4], fill=(255, 0, 0))
        dr.text((x - x0 + 6, y - y0 - 6), pf["ref"], fill=(255, 255, 255))
    out = path(cfg, "qa") / "trains_routes.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    im.convert("RGB").save(out, optimize=True)
    return out


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--qa", action="store_true", help="also write out/qa/trains_routes.png")
    args = ap.parse_args()
    cfg = load_config()
    tc = cfg["trains"]
    district = args.district or tc["district"]
    squares = resolve_squares(cfg, args)
    life_json = path(cfg, "tiles") / f"{district}_life" / "life.json"
    if not life_json.exists():
        print(f"no {life_json}: run 09_life.py --district {district} first (the trains use its projection + masks)")
        return 1
    lj = json.loads(life_json.read_text("utf-8"))
    origin, size = lj["origin_px"], lj["size"]
    src = find_osm(path(cfg, "raw") / "osm", union_bbox([square_bbox(cfg, s) for s in squares]))
    out_dir = path(cfg, "tiles") / f"{district}_trains"
    out_json = out_dir / "trains.json"
    key = hashlib.sha1(json.dumps([{k: v for k, v in tc.items()}, origin, size, src.name, lj.get("key")], sort_keys=True).encode()).hexdigest()[:12]
    newest = max(p.stat().st_mtime for p in [src, life_json, Path(__file__), Path(life09.__file__)])
    if out_json.exists() and out_json.stat().st_mtime > newest and json.loads(out_json.read_text("utf-8")).get("key") == key \
            and not args.force and not args.qa:
        print(f"skip {out_json} (up to date)")
        return 0
    pr = life09.Proj(cfg, origin)
    W, H = size
    ext = Polygon(pr.world(np.array([[0, 0], [W, 0], [W, H], [0, H]], float)))
    osm = load_osm(src, cfg["crs"])
    g = Graph(osm)
    print(f"{district}: {len(g.P)} track nodes, OSM {src.name}")

    # main-line exits at the map edge -> direction
    dirs = list(tc["directions"])
    inside = {n: ext.contains(Point(p)) for n, p in g.P.items()}
    exits: dict[int, str] = {}
    for a in g.adj:
        for b in g.adj[a]:
            t = g.way[(a, b)].tags
            if inside[a] and not inside[b] and t.get("usage") == "main" and not t.get("service"):
                for k, dv in tc["directions"].items():
                    if np.hypot(*(g.P[a] - np.array(dv["at"]))) <= dv["r_m"]:
                        exits[a] = k
    print(f"  {len(exits)} main-line exits: " + ", ".join(f"{k} {sum(v == k for v in exits.values())}" for k in dirs))

    pfs = platform_tracks(cfg, osm, g)
    b = life09.Builder(cfg, pr, None, size)
    sw_ids: dict[int, int] = {}
    routes, plats, bridge_ways = [], [], {}
    raw = []
    for i, pf in enumerate(pfs):
        for way in (0, 1):   # 0 = out (departures), 1 = in (arrivals)
            best: dict[str, tuple[float, list[int]]] = {}
            for node, (cost, seq) in routes_from(g, (pf["buf"], pf["next"]), exits, tc, way == 1).items():
                L = sum(float(np.linalg.norm(g.P[q] - g.P[p])) for p, q in zip(seq, seq[1:]))
                k = exits[node]
                if L <= tc["max_route_m"] and (k not in best or cost < best[k][0]):
                    best[k] = (cost, seq)
            for k, (_, seq) in best.items():
                raw.append((i, k, seq, way))
                for p, q in zip(seq, seq[1:]):
                    w = g.way[(p, q)]
                    if life09.is_bridge(w.tags):
                        bridge_ways[w.id] = w
    b.decks = deck_heights(cfg, squares, origin, b, list(bridge_ways.values()))
    for i, pf in enumerate(pfs):
        mine = [r for r in raw if r[0] == i]
        if not mine:
            print(f"  platform {pf['ref']}: no route to an exit, skipped")
            continue
        line0 = LineString([g.P[n] for n in mine[0][2]])
        stop_m = tc["stop_gap_m"]
        use = line0.project(Point(pf["west"])) - stop_m
        stop = pr.img(np.array([line0.interpolate(stop_m).coords[0]]))[0]
        pi = len(plats)
        plats.append({"ref": pf["ref"], "use_m": round(use, 1), "stop": [round(float(stop[0]), 1), round(float(stop[1]), 1)], "routes": []})
        for _, k, seq, way in mine:
            xy = np.array([g.P[n] for n in seq])
            line = LineString(xy)
            cut = LineString([line.interpolate(d).coords[0] for d in np.r_[stop_m, [line.project(Point(p)) for p in xy[1:]]] if d >= stop_m])
            pieces = b.to_img(cut)
            if len(pieces) != 1:   # clipped into pieces by the map rect: keep the first (from the station)
                pieces = pieces[:1]
            sws = []
            for n in seq[1:-1]:
                if len(g.adj[n]) >= 3:   # switch / crossing
                    dm = line.project(Point(g.P[n])) - stop_m
                    if dm > -stop_m:
                        sws.extend([sw_ids.setdefault(n, len(sw_ids)), round(max(0.0, dm), 1)])
            plats[pi]["routes"].append(len(routes))
            routes.append({"pf": pi, "dir": dirs.index(k), "way": way, "len_m": round(cut.length, 1), "pts": pieces[0], "sw": sws})
    data: dict[str, Any] = {
        "v": 1, "key": key, "district": district, "size": size, "origin_px": origin,
        "dirs": [{"key": k, "name": tc["directions"][k]["name"]} for k in dirs],
        "platforms": plats, "routes": routes, "switches": len(sw_ids),
        "cfg": {k: tc[k] for k in ("view", "move", "gap_s", "platform_gap_s", "retry_s", "plan_back_s", "plan_chunk_s", "keep_s", "per_hour", "first_look",
                                   "classes", "types", "cars", "liveries", "wid_m")},
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    data["tmask"] = train_mask(cfg, squares, origin, size, b, routes, out_dir)
    txt = json.dumps(data, separators=(",", ":"))
    out_json.write_text(txt, "utf-8")
    print(f"  {len(plats)} platforms, {len(routes)} routes, {len(sw_ids)} switches -> {out_json} ({len(txt) / 1024:.0f} KB)")
    for p in plats:
        print(f"    {p['ref']:>3}: usable {p['use_m']:.0f} m, " + ", ".join(("in " if routes[r]["way"] else "out ") + dirs[routes[r]['dir']]
                                                                       + f" {routes[r]['len_m']:.0f} m" for r in p["routes"]))
    if args.qa:
        print(f"  QA: {qa_png(cfg, district, data)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
