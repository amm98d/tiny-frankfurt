"""Shared helpers: config, grid, CLI args."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "project.yaml"
SQUARE_RE = re.compile(r"^x(-?\d+)_y(-?\d+)$")

Bbox = tuple[float, float, float, float]  # min_x, min_y, max_x, max_y (EPSG:25832)
Rect = tuple[int, int, int, int]  # x0, y0, x1, y1 (global px, exclusive end)
Vec3 = tuple[float, float, float]


def load_config() -> dict[str, Any]:
    with CONFIG_PATH.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def data_root() -> Path:
    """#24: checkout that holds data/ + out/ (env TF_DATA_ROOT, e.g. the main checkout when working in a worktree)."""
    r = os.environ.get("TF_DATA_ROOT")
    return Path(r) if r else ROOT


def photo_tif(cfg: dict[str, Any], d: str) -> Path:
    """#24 round 4: the photo layer colour steps read = <d>_<deslate.out_style>.tif (05a_deslate: no flat dark slate)
    when it exists, else <d>_<ai_map.source_style>.tif."""
    s, mos = cfg.get("deslate") or {}, path(cfg, "mosaic")
    f = mos / f"{d}_{s.get('out_style', '')}.tif"
    if s.get("enabled") and d not in (s.get("skip") or []) and f.exists():
        return f
    return mos / f"{d}_{cfg['ai_map']['source_style']}.tif"


def path(cfg: dict[str, Any], key: str) -> Path:
    """Absolute path for a key in cfg['paths'] (web/ always from this checkout, data from data_root())."""
    return (ROOT if key == "web" else data_root()) / cfg["paths"][key]


def district_mosaic_metas(cfg: dict[str, Any], district: str) -> list[dict[str, Any]]:
    """Mosaic JSONs of one district: out/mosaic/<district>_<style>[_suffix].json. #30: the stem after the district must
    start with the file's own style, so "south_*" never picks up another district's files ("south_strip_Z4b")."""
    import json
    out = []
    for p in sorted(path(cfg, "mosaic").glob(f"{district}_*.json")):
        j = json.loads(p.read_text("utf-8"))
        if isinstance(j, dict) and "origin_px" in j and p.stem[len(district) + 1:].startswith(str(j.get("style", ""))):
            out.append(j)
    return out


def base_args(description: str) -> argparse.ArgumentParser:
    """Standard pipeline CLI: --district / --tiles and --force."""
    p = argparse.ArgumentParser(description=description)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--district", help="district name from config")
    g.add_argument("--tiles", help="comma-separated square IDs, e.g. x21_y15,x22_y15")
    p.add_argument("--force", action="store_true", help="redo work already done")
    return p


def box_sum(m: Any, r: int, mode: str = "constant", chunk: int = 512) -> Any:
    """Sum over a centred (2r+1)^2 box (padding: "constant" = zeros or "edge"), any trailing channels, float32 out.
    #20: separable running sums in float64, in strips: a float32 integral image of a city-size mosaic (87 M px) loses
    so much precision that local means turn into colour noise."""
    import numpy as np

    a = np.asarray(m, dtype=np.float32)
    k = 2 * r + 1
    for ax in (0, 1):
        pad = [(0, 0)] * a.ndim
        pad[ax] = (r + 1, r)
        p = np.pad(a, pad, mode=mode)
        out = np.empty_like(a)
        other = 1 - ax
        for i in range(0, a.shape[other], chunk):
            sl = [slice(None)] * a.ndim
            sl[other] = slice(i, i + chunk)
            cs = np.cumsum(p[tuple(sl)], axis=ax, dtype=np.float64)
            hi, lo = [slice(None)] * a.ndim, [slice(None)] * a.ndim
            hi[ax], lo[ax] = slice(k, None), slice(None, -k)
            out[tuple(sl)] = cs[tuple(hi)] - cs[tuple(lo)]
        a = out
    return a


def square_bbox(cfg: dict[str, Any], square_id: str) -> Bbox:
    m = SQUARE_RE.match(square_id)
    if not m:
        raise ValueError(f"bad square id: {square_id}")
    c, r = int(m[1]), int(m[2])
    g = cfg["grid"]
    s = g["square_size_m"]
    x0, y0 = g["origin_x"] + c * s, g["origin_y"] + r * s
    return (x0, y0, x0 + s, y0 + s)


def district_squares(cfg: dict[str, Any], name: str) -> list[str]:
    """Square IDs of a district: its `squares` list if given (#1: non-rectangular sets), else the squares
    inside its bbox (bbox is snapped to the grid)."""
    if "squares" in cfg["districts"][name]:
        return list(cfg["districts"][name]["squares"])
    g = cfg["grid"]
    s = g["square_size_m"]
    b = cfg["districts"][name]["bbox"]
    c0, c1 = (b[0] - g["origin_x"]) // s, (b[2] - g["origin_x"]) // s
    r0, r1 = (b[1] - g["origin_y"]) // s, (b[3] - g["origin_y"]) // s
    return [f"x{c}_y{r}" for r in range(int(r0), int(r1)) for c in range(int(c0), int(c1))]


def resolve_squares(cfg: dict[str, Any], args: argparse.Namespace) -> list[str]:
    if args.district:
        return district_squares(cfg, args.district)
    return [t.strip() for t in args.tiles.split(",") if t.strip()]


def planned_crop(cfg: dict[str, Any], squares: list[str]) -> tuple[list[int], list[int]] | None:
    """#24 batch prep: the crop 05_stitch will give these squares (largest rectangle inside their px_windows), from the
    render JSONs (out/render/<id>.json) alone, so per-district data (09/10/14/19) can be made before the drawn mosaic
    exists. None if a render JSON is missing. Same rule as 05_stitch (its covered_rect)."""
    import importlib

    wins = []
    for s in squares:
        f = path(cfg, "render") / f"{s}.json"
        if not f.exists():
            return None
        x0, y0, w, h = json.loads(f.read_text("utf-8"))["frame"]["px_window"]
        wins.append((x0, y0, x0 + w, y0 + h))
    cx0, cy0, cx1, cy1 = importlib.import_module("05_stitch").covered_rect(wins)
    return [cx0, cy0], [cx1 - cx0, cy1 - cy0]


def union_bbox(boxes: list[Bbox], margin: float = 0.0) -> Bbox:
    return (
        min(b[0] for b in boxes) - margin,
        min(b[1] for b in boxes) - margin,
        max(b[2] for b in boxes) + margin,
        max(b[3] for b in boxes) + margin,
    )


def intersects(a: Bbox, b: Bbox) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


# --- Camera / global image grid -------------------------------------------------------------
# Blender camera rotation_euler = (90° - pitch, 0, yaw): it sits south of the target and looks
# north (rotated by yaw), tilted down by pitch. With an ortho camera, world -> image is one
# linear map shared by all squares, so every render is a window into ONE global image:
#   u = p·right, v = p·up   (metres on the image plane, relative to the grid origin)
#   global pixel = (u / m_per_px, -v / m_per_px)   (y down)
# Each square's render is an integer-aligned pixel window around its projected centre, so
# neighbouring renders overlap pixel-exactly and 05_stitch only has to paste + feather.


def view_axes(cfg: dict[str, Any]) -> tuple[Vec3, Vec3, Vec3]:
    """Camera right, up, back unit vectors in world coords."""
    yaw, pitch = math.radians(cfg["camera"]["yaw_deg"]), math.radians(cfg["camera"]["pitch_deg"])
    right = (math.cos(yaw), math.sin(yaw), 0.0)
    up = (-math.sin(yaw) * math.sin(pitch), math.cos(yaw) * math.sin(pitch), math.cos(pitch))
    back = (math.sin(yaw) * math.cos(pitch), -math.cos(yaw) * math.cos(pitch), math.sin(pitch))
    return right, up, back


def m_per_px(cfg: dict[str, Any]) -> float:
    return cfg["grid"]["square_size_m"] / cfg["render"]["square_px"]


def render_frame(cfg: dict[str, Any], square_id: str) -> dict[str, Any]:
    """Pixel window, camera and needed ground extent for one square (all in EPSG:25832)."""
    g, r = cfg["grid"], cfg["render"]
    right, up, back = view_axes(cfg)
    m = m_per_px(cfg)
    ox, oy = g["origin_x"], g["origin_y"]

    def uv(x: float, y: float, z: float = 0.0) -> tuple[float, float]:
        p = (x - ox, y - oy, z)
        return (sum(a * b for a, b in zip(p, right)), sum(a * b for a, b in zip(p, up)))

    b = square_bbox(cfg, square_id)
    corners = [uv(x, y) for x in (b[0], b[2]) for y in (b[1], b[3])]
    margin = r["overlap_frac"] * g["square_size_m"]
    w_m = max(c[0] for c in corners) - min(c[0] for c in corners) + 2 * margin
    h_m = max(c[1] for c in corners) - min(c[1] for c in corners) + 2 * margin
    w_px, h_px = 2 * math.ceil(w_m / m / 2), 2 * math.ceil(h_m / m / 2)  # even sizes

    cu, cv = uv((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    x0, y0 = round(cu / m - w_px / 2), round(-cv / m - h_px / 2)
    u_c, v_c = (x0 + w_px / 2) * m, -(y0 + h_px / 2) * m  # exact window centre on image plane

    def ground(u: float, v: float, z: float) -> tuple[float, float]:
        """World (x, y) of the point at height z that lands on image-plane (u, v)."""
        p = (u * right[0] + v * up[0], u * right[1] + v * up[1], v * up[2])  # point on image plane
        t = (z - p[2]) / back[2]  # slide along the view ray to height z
        return (ox + p[0] + t * back[0], oy + p[1] + t * back[1])

    target = ground(u_c, v_c, 0.0)
    dist = r["camera_distance_m"]
    pts = [
        ground(u_c + su * w_px * m / 2, v_c + sv * h_px * m / 2, z)
        for su in (-1, 1)
        for sv in (-1, 1)
        for z in (0.0, r["max_building_height_m"])
    ]
    return {
        "square": square_id,
        "m_per_px": m,
        "px_window": [x0, y0, w_px, h_px],  # top-left + size in the global image
        "ortho_scale_m": w_px * m,
        "target": target,  # world point at window centre, z = 0
        "camera_location": (target[0] + back[0] * dist, target[1] + back[1] * dist, back[2] * dist),
        "camera_rotation_deg": (90 - cfg["camera"]["pitch_deg"], 0.0, cfg["camera"]["yaw_deg"]),
        "ground_extent": (
            math.floor(min(p[0] for p in pts)),
            math.floor(min(p[1] for p in pts)),
            math.ceil(max(p[0] for p in pts)),
            math.ceil(max(p[1] for p in pts)),
        ),
    }


EDGE_PIPE = {"trace_px", "close_px", "inset_px", "round_px", "simplify_px", "min_area_px", "min_hole_px"}   # ui.edge keys only 24_edge.py reads


def viewer_page_config(cfg: dict[str, Any], district: str, style: str,
                       allowed: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    """config.json the viewer (web/index.html) reads: made live by 07_serve, written as a file by 08_deploy.
    allowed = styles ?style=X may pick (no UI; default: the served style only). #6: one public style, no switch."""
    v, u = cfg["viewer"], cfg["ui"]
    styles = list(allowed or [style])
    return {"style": style, "district": district, "styles": styles,
            "credits": v["credits"], "credits_link": v.get("credits_link", ""), "credits_short": v.get("credits_short", ""), "max_zoom_pixel_ratio": v["max_zoom_pixel_ratio"],
            "min_pixel_ratio": v["min_pixel_ratio"], "render": v.get("render", {}),
            "gestures": v["gestures"], "ui_background": u["background"],
            "ui_loader": u["loader"], "ui_intro": u["intro"], "ui_recenter": u["recenter"], "ui_layout": u["layout"], "ui_perf": u.get("perf", {}),
            "ui_toggles": u.get("toggles", {}), "ui_inview": u.get("inview", {}),
            "sunset_button": cfg.get("sunset_button"),   # #19 sunset button (web/sunset.js)
            "lines_default_on": cfg["lines"]["ui"]["default_on"], "districts_default_on": cfg["stadtteile"]["ui"]["default_on"], "districts_lo_px": cfg["stadtteile"]["lo_px"],   # #18 fix: lines button state before lines.json is in
            # #11 dice: + map px per metre of height (tall buildings: zoom so chip to ground fits)
            "ui_dice": {**u.get("dice", {}), "px_per_m": math.cos(math.radians(cfg["camera"]["pitch_deg"])) / m_per_px(cfg)},
            "ui_locate": u.get("locate", {}), "geo": geo_info(cfg),   # #29 locate me (web/locate.js)
            # feedback box (web/feedback.js, loaded on the first heart tap with ?v=js_v; server numbers stay server-side)
            "ui_feedback": {**{k: x for k, x in u.get("feedback", {}).items() if k != "server"},
                            "max_message": u.get("feedback", {}).get("server", {}).get("max_message", 1000),
                            "max_name": u.get("feedback", {}).get("server", {}).get("max_name", 60),
                            "js_v": file_hash(path(cfg, "web") / "feedback.js", cfg["deploy"]["hash_len"])}
            if u.get("feedback", {}).get("enabled") and (path(cfg, "web") / "feedback.js").exists() else {},
            "ui_edge": {k: v for k, v in u["edge"].items() if k not in EDGE_PIPE},   # map edge outline (web/edge.js)
            "dzi_info": {s: dzi_info(path(cfg, "tiles") / f"{district}_{s}" / f"{district}_{s}.dzi") for s in styles},
            "halo_px": u["progress"]["halo_px"], "ui_progress_chip": u["progress"].get("chip", True), "bg_info": bg_info(path(cfg, "tiles") / f"{district}_ui" / "bg.json"),
            "v": data_dir_versions(cfg, district),
            "style_base": {s: b for s, b in v.get("style_base", {}).items() if s in styles},
            # #10 Umami analytics; stats.js URL gets ?v= here (loaded by script, so pages.py cannot version it)
            "analytics": {**cfg.get("analytics", {}), "js_v": file_hash(path(cfg, "web") / "stats.js", cfg["deploy"]["hash_len"])}
            if (path(cfg, "web") / "stats.js").exists() else {}, **extra}


def geo_info(cfg: dict[str, Any]) -> dict[str, Any] | None:
    """#29 locate me: ground (z = 0) EPSG:258xx metres -> global image px = A @ (E - origin_x, N - origin_y) (the 09_life
    projection); the viewer subtracts the anchor's mosaic origin (poi.json origin_px) and does the UTM step itself."""
    crs = str(cfg["crs"])
    if not crs.startswith("EPSG:258"):
        return None
    right, up, _ = view_axes(cfg)
    m, g = m_per_px(cfg), cfg["grid"]
    A = [[right[0] / m, right[1] / m], [-up[0] / m, -up[1] / m]]
    return {"A": [[round(v, 9) for v in r] for r in A], "origin": [g["origin_x"], g["origin_y"]],
            "lon0": int(crs[-2:]) * 6 - 183, "k0": 0.9996, "e0": 500000}


def bg_info(f: Path) -> dict[str, Any] | None:
    """#6 first frame: background picture placement (12_sketch bg.json) inlined into config.json, so the page can place
    the low-res background picture in the first frame without another request."""
    if not f.exists():
        return None
    m = json.loads(f.read_text(encoding="utf-8"))
    return {k: m[k] for k in ("origin", "scale", "ext", "lo_scale") if k in m}


# ---------- #7b cache busting: content hashes for ?v= URLs ----------
_HASH: dict[str, tuple[tuple[int, int], str]] = {}


def file_hash(f: Path, n: int = 8) -> str:
    """sha1 of the file content (first n hex chars), cached by (size, mtime) so 07_serve can call it per request."""
    st = f.stat()
    key, sig = str(f), (st.st_size, st.st_mtime_ns)
    hit = _HASH.get(key)
    if not hit or hit[0] != sig:
        hit = (sig, hashlib.sha1(f.read_bytes()).hexdigest())
        _HASH[key] = hit
    return hit[1][:n]


def dir_hash(d: Path, n: int = 8) -> str:
    """One version for a whole data dir (names + content of every file)."""
    h = hashlib.sha1()
    for f in sorted(x for x in d.rglob("*") if x.is_file()):
        h.update(f.relative_to(d).as_posix().encode() + b"\0" + file_hash(f, 40).encode())
    return h.hexdigest()[:n]


def data_dir_versions(cfg: dict[str, Any], district: str) -> dict[str, str]:
    """config.json "v": {"tiles/<d>_ui": hash, "tiles/<d>_life": hash, ...} (non-style data dirs); the viewer adds
    ?v=<hash> to every file it loads from them."""
    tiles, styles = path(cfg, "tiles"), cfg["viewer"]["styles"]
    return {f"tiles/{d.name}": dir_hash(d, cfg["deploy"]["hash_len"]) for d in sorted(tiles.glob(f"{district}_*"))
            if d.is_dir() and d.name[len(district) + 1:] not in styles}


def dzi_info(f: Path) -> dict[str, Any] | None:
    """#6 round 3: DZI header (size, tile size, overlap, format) inlined into config.json, so the viewer skips the .dzi
    request and can start the first-view tiles straight away."""
    if not f.exists():
        return None
    t = f.read_text(encoding="utf-8")
    g = lambda k: re.search(rf'{k}="([^"]+)"', t)[1]  # noqa: E731
    return {"w": int(g("Width")), "h": int(g("Height")), "tile": int(g("TileSize")), "overlap": int(g("Overlap")), "fmt": g("Format")}


def lora_styles(cfg: dict[str, Any]) -> dict[str, str]:
    """#16 --lora: AI chain style names -> LoRA chain names (config lora_train.redraw.styles, e.g. AIC3 -> LORA1C3)."""
    return cfg["lora_train"]["redraw"]["styles"]


# ---------- #24 city mode (DECISIONS T34) ----------
def square_window(cfg: dict[str, Any], square_id: str) -> Rect:
    x0, y0, w, h = render_frame(cfg, square_id)["px_window"]
    return (x0, y0, x0 + w, y0 + h)


def merge_rects(rects: list[Rect]) -> list[Rect]:
    """Union of rects as disjoint row-band rects (fewer, no overlaps): cuts at every y edge, merges x runs per band,
    then joins equal neighbouring bands."""
    ys = sorted({v for r in rects for v in (r[1], r[3])})
    bands: list[tuple[int, int, list[tuple[int, int]]]] = []
    for a, b in zip(ys, ys[1:]):
        xs = sorted((r[0], r[2]) for r in rects if r[1] <= a and r[3] >= b)
        runs: list[tuple[int, int]] = []
        for x0, x1 in xs:
            if runs and x0 <= runs[-1][1]:
                runs[-1] = (runs[-1][0], max(runs[-1][1], x1))
            else:
                runs.append((x0, x1))
        if bands and bands[-1][1] == a and bands[-1][2] == runs:
            bands[-1] = (bands[-1][0], b, runs)
        elif runs:
            bands.append((a, b, runs))
    return [(x0, a, x1, b) for a, b, runs in bands for x0, x1 in runs]


def city_frame(cfg: dict[str, Any], anchor_origin: tuple[int, int]) -> tuple[int, int, int, int]:
    """Pyramid frame (x0, y0, w, h, global px): bbox of every square of config city.frame_districts ("all" =
    city.districts), origin moved to anchor - k * align_px (fixed: adding a district never moves a tile)."""
    c = cfg["city"]
    names = c["districts"] if c.get("frame_districts", "all") == "all" else c["frame_districts"]
    wins = [square_window(cfg, s) for d in names for s in district_squares(cfg, d)]
    x0, y0 = min(w[0] for w in wins), min(w[1] for w in wins)
    x1, y1 = max(w[2] for w in wins), max(w[3] for w in wins)
    a = c["align_px"]
    ax, ay = anchor_origin
    fx, fy = ax - math.ceil((ax - x0) / a) * a, ay - math.ceil((ay - y0) / a) * a
    return fx, fy, x1 - fx, y1 - fy


def mosaic_cover(cfg: dict[str, Any], meta: dict[str, Any]) -> list[Rect]:
    """Global px rects that hold real px of a district mosaic: its JSON cover_px (05_stitch union crop, mosaic px)
    or the whole mosaic rectangle."""
    ox, oy = meta["origin_px"]
    if meta.get("cover_px"):
        return [(ox + a, oy + b, ox + c, oy + d) for a, b, c, d in meta["cover_px"]]
    w, h = meta["size_px"]
    return [(ox, oy, ox + w, oy + h)]
