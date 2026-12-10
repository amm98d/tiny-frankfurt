"""#24 round 4 clean airport runways + taxiways (owner: "they look flooded or bombed"), after 05g_repair, before 23_qc.

The AI drew the runway / taxiway asphalt mottled (green + grey blotches, swirl lines). This repaints it:
  mask    OSM aeroway=runway / taxiway ways buffered to their width (width tag or config), minus aprons (the AI's
          aprons + parked planes stay), on visible render ground px (world xy from the depth pass, as 17_roads v4):
          buildings and street objects in front hide it. Soft (aa_px) edges from the signed distance to the polygon.
          Cached crop out/mosaic/<d>_<runways.mask_file>.npz.
  paint   one even asphalt tone (config, = the map's road grey) x render shade + faint value noise / grain in GLOBAL
          px (identical in every district -> no seams), a thin ink outline where it meets other ground, then crisp
          markings: white centreline dashes, side lines, threshold piano keys, aiming points; yellow taxiway centrelines.
  planes  bright blobs with a thick core (not thin old markings) on the surface stay, with their outline + shadow.
  aprons  (runways.apron.flatten, default off) OSM aprons get one even concrete tone the same way (the AI drew them mottled grey / green);
          planes stay, rendered buildings are not ground px so they stay too.
  sand    (runways.sand) tan / cream px next to the paved surface (AI paved shoulders, blast pads, junction fillets drawn
          as sand) -> asphalt: solid tan areas connected to the surface, up to sand.px out; loose specks stay.
Input kept once as <d>_<style>_prerunway.tif (re-runs read it: idempotent; 05f / 05g re-runs drop the flag).

  .venv/Scripts/python pipeline/05h_runways.py --district airport
"""
from __future__ import annotations

import hashlib
import importlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pyvips
import requests
import shapely
from shapely.geometry import LineString, Polygon
from shapely.ops import substring

from built_mask import oklab, to_rgb
from common import base_args, box_sum, load_config, path
from osm_ground import find_osm, load_osm, parse_m
from shader_style import GROUND, hex_rgb, light_levels, load_passes, world_pos

FLAT = "flat"


def aeroway_osm(cfg: dict[str, Any]) -> Any:
    """Cached Overpass file (prefix aeroway) over runways.area; fetched once (01_fetch_data.fetch_osm)."""
    area = tuple(cfg["runways"]["area"])
    raw = path(cfg, "raw") / "osm"
    try:
        f = find_osm(raw, area, "aeroway")
    except FileNotFoundError:
        importlib.import_module("01_fetch_data").fetch_osm(requests.Session(), cfg, area, False, "aeroway_query", "aeroway")
        f = find_osm(raw, area, "aeroway")
    return load_osm(f, cfg["crs"])


def width(cfg: dict[str, Any], w: Any, kind: str) -> float:
    return parse_m(w.tags.get("width")) or float(cfg["runways"]["width_m"][kind])


def geometry(cfg: dict[str, Any], osm: Any) -> dict[str, Any]:
    """World polygons: runway, taxiway, apron surfaces; white + yellow marking polygons (flat caps)."""
    rc, mk = cfg["runways"], cfg["runways"]["marks"]
    run_ways = [w for w in osm.ways if w.tags.get("aeroway") == "runway"]
    taxi_ways = [w for w in osm.ways if w.tags.get("aeroway") == "taxiway"]
    aprons = [Polygon(w.xy).buffer(0) for w in osm.ways if w.tags.get("aeroway") == "apron" and len(w.xy) >= 4]
    aprons += [g for t, g in osm.areas if t.get("aeroway") == "apron"]
    run = shapely.union_all([LineString(w.xy).buffer(width(cfg, w, "runway") / 2, cap_style=FLAT) for w in run_ways]) \
        if run_ways else Polygon()
    taxi = shapely.union_all([LineString(w.xy).buffer(width(cfg, w, "taxiway") / 2) for w in taxi_ways]) \
        if taxi_ways else Polygon()
    apron = shapely.union_all(aprons) if aprons else Polygon()
    if not apron.is_empty and rc["apron"]["grow_m"]:
        apron = apron.buffer(rc["apron"]["grow_m"])
    white: list[Any] = []
    ends: dict[int, int] = {}
    for w in run_ways:   # a runway split into several ways: thresholds only at ends no other runway way shares
        for n in (w.nodes[:1] + w.nodes[-1:]) if w.nodes else []:
            ends[n] = ends.get(n, 0) + 1
    for w in run_ways:
        line, wd = LineString(w.xy), width(cfg, w, "runway")
        n = line.length
        c, e, t, a = mk["centre"], mk["edge"], mk["threshold"], mk["aiming"]
        pos = c["end_m"]
        while pos + c["dash_m"] <= n - c["end_m"]:
            white.append(substring(line, pos, pos + c["dash_m"]).buffer(c["w_m"] / 2, cap_style=FLAT))
            pos += c["dash_m"] + c["gap_m"]
        for s in (1, -1):
            off = line.offset_curve(s * (wd / 2 - e["inset_m"] - e["w_m"] / 2))
            if not off.is_empty:
                white.append(off.buffer(e["w_m"] / 2, cap_style=FLAT))
        for k, node in ((0, w.nodes[0] if w.nodes else None), (1, w.nodes[-1] if w.nodes else None)):
            if node is not None and ends.get(node, 0) > 1:
                continue
            p0 = np.array(line.interpolate(0 if k == 0 else n).coords[0])
            p1 = np.array(line.interpolate(min(n, 1.0) if k == 0 else max(0, n - 1.0)).coords[0])
            u = (p1 - p0) / max(np.linalg.norm(p1 - p0), 1e-9)   # into the runway
            v = np.array([-u[1], u[0]])
            half = wd / 2 - t["edge_m"]
            o = t["centre_gap_m"] / 2
            while o + t["w_m"] <= half:
                for sd in (1, -1):
                    mid = p0 + v * sd * (o + t["w_m"] / 2)
                    white.append(LineString([mid + u * t["inset_m"], mid + u * (t["inset_m"] + t["len_m"])])
                                 .buffer(t["w_m"] / 2, cap_style=FLAT))
                o += t["w_m"] + t["gap_m"]
            if n > 2 * (a["at_m"] + a["len_m"]):
                for sd in (1, -1):
                    mid = p0 + v * sd * (a["off_m"] + a["w_m"] / 2)
                    white.append(LineString([mid + u * a["at_m"], mid + u * (a["at_m"] + a["len_m"])])
                                 .buffer(a["w_m"] / 2, cap_style=FLAT))
    yellow: list[Any] = []
    if mk["taxi_centre"]["enabled"]:
        yellow = [LineString(w.xy).buffer(mk["taxi_centre"]["w_m"] / 2, cap_style=FLAT) for w in taxi_ways]
    wu = shapely.union_all(white).intersection(run) if white else Polygon()
    yu = shapely.union_all(yellow).difference(run).difference(apron) if yellow else Polygon()
    return {"run": run, "taxi": taxi, "surf": shapely.union_all([run, taxi]), "apron": apron, "white": wu, "yellow": yu}


class Shape:
    """A world polygon with its prepared shells for one px size (m per px): signed px distance to its edge."""

    def __init__(self, geom: Any, px_m: float, aa: float, reach_px: float = 0.0, out_px: float = 0.0) -> None:
        self.empty = geom.is_empty
        if self.empty:
            return
        self.px_m = px_m
        self.g, self.edge = geom, geom.boundary
        self.outer = geom.buffer(px_m * max(aa + 1, out_px))
        self.inner = geom.buffer(-px_m * max(aa + 1, reach_px))
        for x in (self.g, self.edge, self.outer, self.inner):
            shapely.prepare(x)

    def dist(self, W: np.ndarray) -> np.ndarray:
        """Signed distance in px (+ inside) near the edge; far outside -99, deep inside +99."""
        out = np.full(len(W), -99.0, np.float32)
        if self.empty or not len(W):
            return out
        idx = np.nonzero(shapely.contains_xy(self.outer, W[:, 0], W[:, 1]))[0]
        if not len(idx):
            return out
        deep = shapely.contains_xy(self.inner, W[idx, 0], W[idx, 1]) if not self.inner.is_empty             else np.zeros(len(idx), bool)
        out[idx[deep]] = 99.0
        e = idx[~deep]
        if len(e):
            d = shapely.distance(self.edge, shapely.points(W[e, 0], W[e, 1])) / self.px_m
            out[e] = np.where(shapely.contains_xy(self.g, W[e, 0], W[e, 1]), d, -d)
        return out


def sig(cfg: dict[str, Any]) -> str:
    return hashlib.sha1(json.dumps(cfg["runways"], sort_keys=True).encode()).hexdigest()[:12]


def build_mask(cfg: dict[str, Any], d: str, meta: dict[str, Any], force: bool) -> dict[str, Any] | None:
    """Mosaic-crop arrays: d (signed px to the surface edge, 99 far inside), apron / white / yellow alpha, lit 0..1."""
    rc = cfg["runways"]
    mos = path(cfg, "mosaic")
    f = mos / f"{d}_{rc['mask_file']}.npz"
    key = json.dumps({k: rc[k] for k in ("width_m", "aa_px", "marks", "area", "shade", "ink")}
                     | {"sh": rc["shoulder"]["px"], "sand": rc["sand"]["px"],
                        "apron": [rc["apron"]["enabled"], rc["apron"]["grow_m"]]}, sort_keys=True)
    newest = max((path(cfg, "render") / f"{s}.exr").stat().st_mtime for s in meta["squares"])
    if f.exists() and not force and f.stat().st_mtime > newest:
        z = np.load(f, allow_pickle=False)
        if str(z["key"]) == key:
            return {k: z[k] for k in z.files}
    G = geometry(cfg, aeroway_osm(cfg))
    gb = G["surf"].bounds
    g = cfg["grid"]
    (ox, oy), (w, h) = meta["origin_px"], meta["size_px"]
    frames = []
    for s in meta["squares"]:
        fr = json.loads((path(cfg, "render") / f"{s}.json").read_text("utf-8"))["frame"]
        e = fr["ground_extent"]
        if e[0] < gb[2] and e[2] > gb[0] and e[1] < gb[3] and e[3] > gb[1]:
            frames.append((s, fr))
    if not frames:
        print(f"{d}: no runway / taxiway in its squares")
        return None
    xs0 = [max(0, fr["px_window"][0] - ox) for _, fr in frames]
    ys0 = [max(0, fr["px_window"][1] - oy) for _, fr in frames]
    xs1 = [min(w, fr["px_window"][0] + fr["px_window"][2] - ox) for _, fr in frames]
    ys1 = [min(h, fr["px_window"][1] + fr["px_window"][3] - oy) for _, fr in frames]
    cx, cy, cw, ch = min(xs0), min(ys0), max(xs1) - min(xs0), max(ys1) - min(ys0)
    D = np.full((ch, cw), -99.0, np.float32)
    DA = np.full((ch, cw), -99.0, np.float32)
    WH, YE = (np.zeros((ch, cw), np.float32) for _ in range(2))
    LIT = np.ones((ch, cw), np.float32)
    amb, sun = light_levels(cfg["render"])
    so_min, aa = cfg["street"]["so_min"], rc["aa_px"]
    reach = max(rc["shoulder"]["px"], rc["sand"]["px"] if rc["sand"]["enabled"] else 0) + 1   # px out of the surface
    S: dict[float, dict[str, Shape]] = {}
    for s, fr in frames:
        p = load_passes(path(cfg, "render") / f"{s}.exr")
        car = p["so"] > so_min if "so" in p else np.zeros(p["depth"].shape, bool)
        ys, xs = np.nonzero((p["mat"] == GROUND) & ~car)
        W = world_pos(p["depth"], ys, xs, fr, cfg) + (g["origin_x"], g["origin_y"], 0.0)
        pre = (W[:, 0] >= gb[0] - 50) & (W[:, 0] <= gb[2] + 50) & (W[:, 1] >= gb[1] - 50) & (W[:, 1] <= gb[3] + 50)
        ys, xs, W = ys[pre], xs[pre], W[pre]
        pm = fr["m_per_px"]
        if pm not in S:
            S[pm] = {k: Shape(G[k], pm, aa, rc["ink"]["px"] + 1 if k in ("surf", "apron") else 0,
                              reach + 1 if k in ("surf", "apron") else 0) for k in ("surf", "apron", "white", "yellow")}
        sp = S[pm]
        ds = sp["surf"].dist(W)
        da = sp["apron"].dist(W) if rc["apron"]["enabled"] else np.full(len(W), -99.0, np.float32)
        on = (ds > -max(aa, reach)) | (da > -max(aa, reach))
        ys, xs, W, ds, da = ys[on], xs[on], W[on], ds[on], da[on]
        wh = np.clip(0.5 + sp["white"].dist(W) / aa, 0, 1)
        ye = np.clip(0.5 + sp["yellow"].dist(W) / aa, 0, 1)
        lit = np.clip((p["light"][ys, xs] - amb) / sun / rc["shade"]["t"], 0, 1)
        Y, X = ys + fr["px_window"][1] - oy - cy, xs + fr["px_window"][0] - ox - cx
        ok = (Y >= 0) & (Y < ch) & (X >= 0) & (X < cw)
        Y, X = Y[ok], X[ok]
        D[Y, X] = np.maximum(D[Y, X], ds[ok])   # squares overlap: same world -> same px
        DA[Y, X] = np.maximum(DA[Y, X], da[ok])
        WH[Y, X] = np.maximum(WH[Y, X], wh[ok])
        YE[Y, X] = np.maximum(YE[Y, X], ye[ok])
        LIT[Y, X] = lit[ok]
        print(f"  {s}: {int(ok.sum())} runway / taxiway px", flush=True)
    out = {"key": np.array(key), "crop": np.array([cx, cy, cw, ch]), "D": D, "DA": DA,
           "WH": (WH * 255).astype(np.uint8), "YE": (YE * 255).astype(np.uint8), "LIT": (LIT * 255).astype(np.uint8)}
    np.savez_compressed(f, **out)
    return out


def noise(cfg: dict[str, Any], gx0: int, gy0: int, w: int, h: int) -> np.ndarray:
    """Oklab L offset from global px: smooth value noise (cell_px) + per-px grain; same in every district."""
    n = cfg["runways"]["noise"]
    c, seed = n["cell_px"], n["seed"]

    def hsh(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        v = (x.astype(np.int64) * 374761393 + y.astype(np.int64) * 668265263 + seed * 144665) & 0xFFFFFFFF
        v = ((v ^ (v >> 13)) * 1274126177) & 0xFFFFFFFF
        return ((v ^ (v >> 16)) & 0xFFFF).astype(np.float32) / 65535.0 * 2 - 1

    gx = np.arange(gx0, gx0 + w)
    gy = np.arange(gy0, gy0 + h)
    cx, cy = np.floor_divide(gx, c), np.floor_divide(gy, c)
    fx, fy = (gx - cx * c) / c, (gy - cy * c) / c
    fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    X, Y = np.meshgrid(cx, cy)
    FX, FY = np.meshgrid(fx, fy)
    v = (hsh(X, Y) * (1 - FX) + hsh(X + 1, Y) * FX) * (1 - FY) + (hsh(X, Y + 1) * (1 - FX) + hsh(X + 1, Y + 1) * FX) * FY
    GX, GY = np.meshgrid(gx, gy)
    return v * n["l_amp"] + hsh(GX * 7 + 3, GY * 13 + 5) * n["grain"]


def plane_keep(cfg: dict[str, Any], px: np.ndarray, surf: np.ndarray) -> np.ndarray:
    """0..1: the AI's planes (bright blobs with a thick core) on the surface + their outline and shadow."""
    pl = cfg["runways"]["planes"]
    lab = oklab(px)
    L = lab[..., 0]
    bright = (L > pl["l_min"]) & (np.hypot(lab[..., 1], lab[..., 2]) < pl["c_max"]) \
        & (box_sum(surf, pl["shadow_px"], "constant") > 0)   # c_max: white planes, not cream sand / AI blobs
    if not bright.any():
        return np.zeros(L.shape, np.float32)
    r = pl["core_r"]
    core = box_sum(bright, r, "constant") >= (2 * r + 1) ** 2 - 0.5
    lab_im = pyvips.Image.new_from_memory(np.ascontiguousarray(bright.astype(np.uint8)).tobytes(),
                                          L.shape[1], L.shape[0], 1, "uchar").labelregions()
    lb = np.ndarray(buffer=lab_im.write_to_memory(), dtype=np.int32, shape=L.shape)
    area = np.bincount(lb[bright], minlength=lb.max() + 1)
    corec = np.bincount(lb[core & bright], minlength=lb.max() + 1)
    good = (area >= pl["min_px"]) & (corec >= pl["min_core"])
    plane = bright & good[lb]
    if not plane.any():
        return np.zeros(L.shape, np.float32)
    near = box_sum(plane, pl["keep_px"], "constant") > 0
    shadow = (box_sum(plane, pl["shadow_px"], "constant") > 0) & (L < pl["dark_l"])
    keep = (near | shadow).astype(np.float32)
    f = pl["feather_px"]
    return np.clip(box_sum(keep, f, "edge") / (2 * f + 1) ** 2, 0, 1) if f else keep


def label(m: np.ndarray) -> np.ndarray:
    im = pyvips.Image.new_from_memory(np.ascontiguousarray(m.astype(np.uint8)).tobytes(), m.shape[1], m.shape[0], 1, "uchar")
    return np.ndarray(buffer=im.labelregions().write_to_memory(), dtype=np.int32, shape=m.shape)


def feather(m: np.ndarray, f: int) -> np.ndarray:
    m = m.astype(np.float32)
    return np.clip(box_sum(m, f, "edge") / (2 * f + 1) ** 2, 0, 1) if f else m


def sand_alpha(cfg: dict[str, Any], lab0: np.ndarray, Dc: np.ndarray) -> np.ndarray:
    """0..1: solid tan / cream areas outside the paved surface, within sand.px of it and touching it."""
    sd = cfg["runways"]["sand"]
    L, a, b = lab0[..., 0], lab0[..., 1], lab0[..., 2]
    tan = (L > sd["l"][0]) & (L < sd["l"][1]) & (a > sd["a_min"]) & (b > sd["b_min"])
    r = sd["r"]
    tan = box_sum(tan, r, "edge") / (2 * r + 1) ** 2 > sd["share"]
    cand = tan & (Dc > -sd["px"]) & (Dc < 0.5)
    if not cand.any():
        return np.zeros(Dc.shape, np.float32)
    lb = label(cand)
    seed = cand & (box_sum(Dc > -1.0, 2, "constant") > 0)
    n = lb.max() + 1
    area = np.bincount(lb[cand], minlength=n)
    touch = np.bincount(lb[seed], minlength=n)
    good = (area >= sd["min_px"]) & (touch > 0)
    return feather(cand & good[lb], sd["feather_px"])


def calm_alpha(cfg: dict[str, Any], lab0: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Apron ground (the AI's mottled grey / green / tan blotches) to repaint: (0..1 alpha, 0..1 detail weight).
    Objects stay: ink lines, white planes, vivid colours + a keep_px ring. In neighbourhoods dense with objects (AI
    buildings, parked plane rows) the repaint keeps the fine light / dark detail (L minus its local mean)."""
    c = cfg["runways"]["apron"]["calm"]
    L, C = lab0[..., 0], np.hypot(lab0[..., 1], lab0[..., 2])
    white = (L > c["white_l"]) & (C < c["white_c"])
    vivid = (C > c["vivid_c"]) & (lab0[..., 1] > c["vivid_a_min"])
    obj = (L < c["ink_l"]) | white | vivid
    t = cfg["runways"]["apron"]["tree"]   # the AI drew fake forests on some aprons (pink / olive canopies + ink rings): clear them, not objects
    A_, B_ = lab0[..., 1], lab0[..., 2]
    canopy = ((A_ > t["pink_a_min"]) & (B_ < t["pink_b_max"]) & (L > t["pink_l_min"]) & (C < t["pink_c_max"])) \
        | ((A_ < t["olive_a_max"]) & (B_ > t["olive_b_min"]))
    r = t["r"]
    k = (2 * r + 1) ** 2
    forest = (box_sum(canopy, r, "edge") / k >= t["share"]) & (box_sum(white, r, "edge") / k <= t["white_max"])
    if t["enabled"]:
        obj &= ~forest | white
    r = c["dense_r"]
    dense = box_sum(obj, r, "edge") / (2 * r + 1) ** 2 >= c["dense_max"]
    near = box_sum(obj, c["keep_px"], "constant") > 0
    return feather(~(obj | near), c["feather_px"]), feather(dense, r)


def compose(cfg: dict[str, Any], px: np.ndarray, M: dict[str, np.ndarray], gx0: int, gy0: int) -> tuple[np.ndarray, int]:
    rc = cfg["runways"]
    aa = rc["aa_px"]
    Dd, Da = M["D"], M["DA"]
    flat = rc["apron"]["flatten"]                    # off: aprons keep the AI ground (owner: planes looked broken)
    A = np.clip(0.5 + Da / aa, 0, 1)                 # OSM apron (concrete)
    a_run = np.clip(0.5 + Dd / aa, 0, 1) * (1 - A)   # runway / taxiway (asphalt; inside an apron the apron rule)
    Dc = np.maximum(Dd, Da) if flat else Dd          # signed px to the painted paved area
    a_pave = np.maximum(a_run, A) if flat else a_run
    if not (a_pave > 0).any():
        return px, 0
    keep = plane_keep(cfg, px, a_pave > 0.5)
    lab0 = oklab(px)
    detail = np.zeros(A.shape, np.float32)
    if flat and A.any():
        ca, dw = calm_alpha(cfg, lab0)
        a_pave = np.maximum(a_run, A * ca)
        c = rc["apron"]["calm"]
        r = c["detail_r"]
        detail = A * dw * c["detail_gain"] * (lab0[..., 0] - box_sum(lab0[..., 0], r, "edge") / (2 * r + 1) ** 2)
    # shoulders: the AI drew the asphalt wider than OSM (paved shoulders, fillets): grey-looking px near the surface
    so = rc["shoulder"]
    grey = (np.hypot(lab0[..., 1], lab0[..., 2]) < so["c_max"]) & (lab0[..., 0] > so["l_min"]) & (lab0[..., 0] < so["l_max"])
    r = so["r"]
    grey = feather(box_sum(grey, r, "edge") / (2 * r + 1) ** 2 > so["share"], so["feather_px"])
    band = (Dc > -so["px"]) & (Dc < 0.5)
    a_sh = np.where(band, grey * np.clip((Dc + so["px"]) / 4, 0, 1), 0)
    if rc["sand"]["enabled"]:
        a_sh = np.maximum(a_sh, sand_alpha(cfg, lab0, Dc))
    if not flat:
        a_sh = a_sh * (1 - A)                        # aprons untouched
    alpha = np.maximum(a_pave, a_sh) * (1 - keep)
    lit = M["LIT"] / 255.0
    sh = rc["shade"]["l_gain"]
    base = oklab(np.array([hex_rgb(rc["asphalt_hex"]["runway"])], np.uint8))[0]
    con = oklab(np.array([hex_rgb(rc["apron"]["hex"])], np.uint8))[0]
    lab = np.empty(px.shape, np.float32)
    for i in range(3):
        lab[..., i] = base[i] * (1 - A) + con[i] * A if flat else base[i]
    lab[..., 0] = lab[..., 0] * (sh + (1 - sh) * lit) + noise(cfg, gx0, gy0, px.shape[1], px.shape[0]) + detail
    ink = rc["ink"]
    r = int(ink["px"]) + 2
    shn = box_sum(a_sh, r, "edge") / (2 * r + 1) ** 2   # no outline inside a painted shoulder
    iw = (np.clip(ink["px"] - Dc + 0.5, 0, 1) * (Dc > -0.5) * ink["alpha"] * np.clip(1 - 2 * shn, 0, 1)
          * (1 if flat else 1 - A))[..., None]
    lab = lab * (1 - iw) + oklab(np.array([hex_rgb(ink["hex"])], np.uint8))[0] * iw
    for k, hx in (("WH", rc["white_hex"]), ("YE", rc["yellow_hex"])):
        m = (M[k] / 255.0)[..., None]
        if m.any():
            c = oklab(np.array([hex_rgb(hx)], np.uint8))[0]
            cl = np.broadcast_to(c, lab.shape).copy()
            cl[..., 0] = c[0] * (sh + (1 - sh) * lit)
            lab = lab * (1 - m) + cl * m
    new = to_rgb(lab).astype(np.float32)
    a = alpha[..., None]
    out = np.clip(px * (1 - a) + new * a + 0.5, 0, 255).astype(np.uint8)
    return out, int((alpha > 0.5).sum())


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    cfg = load_config()
    rc, st = cfg["runways"], cfg["city"]["style"]
    d = args.district
    if d not in rc["districts"]:
        print(f"{d}: not in runways.districts, nothing to do")
        return 0
    mos = path(cfg, "mosaic")
    tif, js = mos / f"{d}_{st}.tif", mos / f"{d}_{st}.json"
    pre, pjs = mos / f"{d}_{st}_prerunway.tif", mos / f"{d}_{st}_prerunway.json"
    meta = json.loads(js.read_text("utf-8"))
    s = sig(cfg)
    if meta.get("runways") == s and not args.force:
        print("skip (up to date)")
        return 0
    if not meta.get("runways"):
        shutil.copy(tif, pre)
        pjs.write_text(json.dumps(meta, indent=1), "utf-8")
    elif not pre.exists():
        print(f"{tif.name} is marked runway-cleaned but {pre.name} is missing")
        return 1
    meta = json.loads(pjs.read_text("utf-8"))
    M = build_mask(cfg, d, meta, args.force)
    img = pyvips.Image.new_from_file(str(pre))[:3]
    n = 0
    if M is not None:
        cx, cy, cw, ch = (int(v) for v in M["crop"])
        ox, oy = meta["origin_px"]
        sh, ov = rc["stripe_px"], rc["overlap_px"]
        patch = np.empty((ch, cw, 3), np.uint8)
        for y0 in range(0, ch, sh):
            y1 = min(ch, y0 + sh)
            a, b = max(0, y0 - ov), min(ch, y1 + ov)
            px = np.ndarray(buffer=img.crop(cx, cy + a, cw, b - a).write_to_memory(), dtype=np.uint8, shape=(b - a, cw, 3))
            Ms = {k: M[k][a:b] for k in ("D", "DA", "WH", "YE", "LIT")}
            o, k = compose(cfg, px, Ms, ox + cx, oy + cy + a)
            patch[y0:y1] = o[y0 - a:y1 - a]
            n += int(np.count_nonzero(np.maximum(Ms["D"], Ms["DA"])[y0 - a:y1 - a] > 0))
            print(f"  rows {y0}-{y1}", flush=True)
        img = img.insert(pyvips.Image.new_from_memory(patch.tobytes(), cw, ch, 3, "uchar"), cx, cy)
    t = cfg["stitch"]["tiff"]
    tmp = tif.with_suffix(".tmp.tif")
    img.copy(interpretation="srgb").tiffsave(str(tmp), compression=t["compression"], tile=True, tile_width=t["tile_px"],
                                             tile_height=t["tile_px"], bigtiff=True)
    tmp.replace(tif)
    js.write_text(json.dumps({**meta, "runways": s}, indent=1), "utf-8")
    print(f"{tif.name}: {n} runway / taxiway px repainted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
