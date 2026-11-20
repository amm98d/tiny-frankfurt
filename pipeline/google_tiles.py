"""T55: Google Photorealistic 3D Tiles for a square, rendered with our frozen camera (colour test only).

Steps per square (each cached, re-runs skip done work unless --force):
  1. traverse the tileset: only tiles whose bounding box meets the square's camera view volume, refined until
     geometricError <= google.max_geometric_error_m. Every HTTP response is cached in data/google/cache/
     (keyed by URL path, no key/session), so re-runs make no requests. Requests are counted per day in
     data/google/requests.json and the run aborts before it passes the per-run / per-day limits.
  2. decode each .glb (Draco) and move it into our scene coords: ECEF -> ETRS89 UTM32 + DHHN2016 height
     (GCG2016 geoid grid), minus a terrain surface made from the LoD2 building base heights (our buildings are
     flattened to z = 0, so Google gets flattened the same way) -> data/google/<id>/mesh/*.npz + textures.
  3. Blender (blender/render_google.py): unlit base colour, same ortho camera as out/render/<id>.json.
     -> out/google/<id>.png (RGBA, alpha 0 = no Google geometry), out/google/<id>_depth.exr (Depth.Z = same
     convention as our EXR: distance along the view axis from the camera).
  4. out/google/<id>_overlay.png (our geometry edges in red over Google) + alignment check (phase correlation of
     depth-edge maps) -> out/google/<id>_align.json, and a Paulskirche crop side by side.
--dry: only step 1 without downloading .glb files (json sub-tilesets are still fetched), prints the count.
The API key is read from google.key_file and never printed or written anywhere.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, urljoin, urlparse

import numpy as np
import OpenEXR
import pyproj
import requests
from PIL import Image
from pyproj import Transformer

from common import ROOT, base_args, load_config, path, resolve_squares, view_axes
from tools import find_blender

BLENDER_SCRIPT = ROOT / "pipeline" / "blender" / "render_google.py"
Y_UP_TO_Z_UP = np.array([[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1]], float)  # 3D Tiles spec


class QuotaStop(RuntimeError):
    pass


# --- HTTP: key, session, counting, cache ---------------------------------------------------------


class Fetcher:
    """GET with cache + per-day request counting. Never prints the key."""

    def __init__(self, g: dict[str, Any], cache: Path, dry: bool) -> None:
        self.g, self.cache, self.dry = g, cache, dry
        self.key = (ROOT / g["key_file"]).read_text("utf-8").strip()
        self.session: str | None = None
        self.lock = threading.RLock()
        self.count_file = ROOT / g["cache_dir"] / "requests.json"  # stays in cache_dir when the tile cache is on cache_store
        self.counts = json.loads(self.count_file.read_text("utf-8")) if self.count_file.exists() else {}
        # Google quotas reset at midnight Pacific time (approx. UTC-8)
        self.day = (datetime.now(timezone.utc) - timedelta(hours=8)).strftime("%Y-%m-%d")
        self.run = {"root": 0, "tile": 0}
        self.http = requests.Session()
        self.session_file = ROOT / g["cache_dir"] / "session.json"  # gitignored; reused while young (saves root requests)
        if self.session_file.exists():
            d = json.loads(self.session_file.read_text("utf-8"))
            if time.time() - d["t"] < g["session_max_age_s"]:
                self.session = d["session"]

    @contextmanager
    def _xlock(self) -> Iterator[None]:
        """Lock shared by all google_tiles processes (batch drivers run squares in parallel): request counts and the
        root session are read-modified-written under it, so no process overwrites another's counts or makes a second
        root request for a session another process just fetched. A lock older than 60 s is stale (killed process)."""
        # every caller holds self.lock, so one thread per process is in here: a plain depth counter is enough
        if getattr(self, "_xdepth", 0):  # re-entered (root request under the session lock)
            self._xdepth += 1
            try:
                yield
            finally:
                self._xdepth -= 1
            return
        lf = ROOT / self.g["cache_dir"] / "requests.lock"
        while True:
            try:
                fd = os.open(lf, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except (FileExistsError, PermissionError):  # Windows: PermissionError while the holder deletes it
                try:
                    if time.time() - lf.stat().st_mtime > 60:
                        lf.unlink()
                        continue
                except OSError:
                    pass
                time.sleep(0.01)
        self._xdepth = 1
        try:
            yield
        finally:
            self._xdepth = 0
            os.close(fd)
            try:
                lf.unlink()
            except OSError:
                pass

    def redact(self, s: str) -> str:
        return s.replace(self.key, "<KEY>") if self.key else s

    def _count(self, kind: str) -> None:
        lim = self.g["limits"]
        with self.lock, self._xlock():
            try:  # other processes count too: start from the file (never below what this process knows)
                disk = json.loads(self.count_file.read_text("utf-8"))
                mem = self.counts.get(self.day, {})
                self.counts = disk
                d = self.counts.setdefault(self.day, {"root": 0, "tile": 0})
                for k, v in mem.items():
                    d[k] = max(d.get(k, 0), v)
            except (OSError, ValueError):
                pass
            day = self.counts.setdefault(self.day, {"root": 0, "tile": 0})
            if self.run[kind] >= lim[f"{kind}_per_run"] or day[kind] >= lim[f"{kind}_per_day"] - lim["day_reserve"][kind]:
                raise QuotaStop(f"{kind} request limit reached (run {self.run[kind]}, today {day[kind]})")
            self.run[kind] += 1
            day[kind] += 1
            self._save_counts()

    def _save_counts(self) -> None:
        """Atomic write with retries: on Windows another process (indexer, antivirus, a reader) can briefly hold the
        file and a plain write fails with Errno 22. Counts stay correct in memory; a failed save is retried next time."""
        tmp = self.count_file.with_suffix(".json.tmp")
        for attempt in range(5):
            try:
                tmp.write_text(json.dumps(self.counts, indent=1), "utf-8")
                os.replace(tmp, self.count_file)
                return
            except OSError:
                time.sleep(0.2 * (attempt + 1))

    def _get(self, url: str, kind: str) -> bytes:
        self._count(kind)
        q = {"key": self.key} | ({"session": self.session} if self.session and kind == "tile" else {})
        for attempt in range(3):
            try:
                r = self.http.get(url.split("?")[0], params=q, timeout=self.g["timeout_s"])
            except requests.RequestException as e:
                err = self.redact(str(e))
            else:
                if r.status_code == 200:
                    return r.content
                err = f"HTTP {r.status_code}: {self.redact(r.text[:300])}"
                if r.status_code in (400, 401, 403, 404):
                    break
            time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"GET {urlparse(url).path} failed: {err}")

    def cache_path(self, url: str) -> Path:
        p = urlparse(url).path
        ext = Path(p).suffix or ".bin"
        f = self.cache / f"{hashlib.sha1(p.encode()).hexdigest()}{ext}"
        old = getattr(self, "old", None)  # cache moved to the SSD: take an old HDD copy over on first use
        if old is not None and not f.exists() and (o := old / f.name).exists():
            tmp = f.with_suffix(f.suffix + f".{os.getpid()}.mv")
            shutil.copyfile(o, tmp)
            tmp.replace(f)
        return f

    def root(self) -> tuple[dict, str]:
        """Root tileset (cached). A fresh copy is fetched only when a session is needed for downloads."""
        url = self.g["root_url"]
        f = self.cache / "root.json"
        if not f.exists():
            self._fresh_root()
        return json.loads(f.read_text("utf-8")), url

    def _fresh_root(self) -> None:
        data = self._get(self.g["root_url"], "root")
        # Child paths differ between root responses, so the FIRST root.json stays the cache key for the whole tree
        # (a newer root only provides a fresh session; old paths + new session work).
        if not (self.cache / "root.json").exists():
            (self.cache / "root.json").write_bytes(data)
        uris = []

        def walk(t: dict) -> None:
            for c in [t.get("content", {})] + t.get("contents", []):
                if "uri" in c:
                    uris.append(c["uri"])
            for ch in t.get("children", []):
                walk(ch)

        walk(json.loads(data)["root"])
        for u in uris:
            s = parse_qs(urlparse(u).query).get("session")
            if s:
                self.session = s[0]
                self.session_file.write_text(json.dumps({"session": s[0], "t": time.time()}), "utf-8")
                return
        raise RuntimeError("no session in root.json")

    def get(self, url: str, download: bool = True) -> bytes | None:
        f = self.cache_path(url)
        if f.exists():
            return f.read_bytes()
        if not download:
            return None
        with self.lock:
            if self.session is None:
                with self._xlock():  # another process may have fetched a fresh root meanwhile: reuse its session
                    if self.session_file.exists():
                        d = json.loads(self.session_file.read_text("utf-8"))
                        if time.time() - d["t"] < self.g["session_max_age_s"]:
                            self.session = d["session"]
                    if self.session is None:
                        self._fresh_root()
        data = self._get(url, "tile")
        tmp = f.with_suffix(f.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(f)
        return data


# --- geometry: view volume, culling -------------------------------------------------------------


def transformers(g: dict[str, Any], grids: Path) -> tuple[Any, Transformer]:
    """to_local(x, y, z): Google ECEF (WGS84 ~ ITRF2020 at itrf_epoch) -> ETRF2000 ECEF -> UTM32 + DHHN2016 normal
    height (GCG2016 grid). inv: local -> ECEF without the ITRF step (< 1 m, only used for culling)."""
    grid = grids / g["geoid_grid"]
    if not grid.exists():
        grids.mkdir(parents=True, exist_ok=True)
        r = requests.get(g["geoid_grid_url"], timeout=g["timeout_s"])
        r.raise_for_status()
        grid.write_bytes(r.content)
    pyproj.datadir.append_data_dir(str(grids))
    fwd = Transformer.from_crs(g["ecef_crs"], g["local_crs"], always_xy=True)
    inv = Transformer.from_crs(g["local_crs"], g["ecef_crs"], always_xy=True)
    itrf = Transformer.from_crs(g["itrf_crs"], g["ecef_crs"]) if g.get("itrf_crs") else None

    def to_local(x: np.ndarray, y: np.ndarray, z: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        if itrf:
            x, y, z, _ = itrf.transform(x, y, z, np.full(len(x), g["itrf_epoch"]))
        return tuple(np.asarray(a) for a in fwd.transform(x, y, z))

    return to_local, inv


def view_volume(cfg: dict[str, Any], frame: dict[str, Any], z_ref: float, inv: Transformer) -> np.ndarray:
    """8 ECEF corners of the camera window prism cut by the height slab (z_range around z_ref, NHN)."""
    g = cfg["google"]
    right, up, back = (np.array(a) for a in view_axes(cfg))
    m, (x0, y0, w, h) = frame["m_per_px"], frame["px_window"]
    pad = g["margin_m"]
    ox, oy = cfg["grid"]["origin_x"], cfg["grid"]["origin_y"]
    pts = []
    for u in (x0 * m - pad, (x0 + w) * m + pad):
        for v in (-y0 * m + pad, -(y0 + h) * m - pad):
            for z in g["z_range_m"]:
                p = u * right + v * up
                t = (z - p[2]) / back[2]
                q = p + t * back
                pts.append((ox + q[0], oy + q[1], z_ref + z))
    a = np.array(pts)
    return np.stack(inv.transform(a[:, 0], a[:, 1], a[:, 2]), -1)


def box_of(bv: dict, T: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    if "box" not in bv:
        return None  # region / sphere: treat as visible (only near the root)
    b = np.array(bv["box"], float)
    c = T[:3, :3] @ b[:3] + T[:3, 3]
    H = T[:3, :3] @ b[3:].reshape(3, 3).T  # columns = half axes
    return c, H


def sat_intersects(c: np.ndarray, H: np.ndarray, P: np.ndarray, margin: float) -> bool:
    """Separating axis test: oriented box (centre c, half-axes H columns) vs parallelepiped corners P (8, 3)."""
    # P index = ((iu * 2) + iv) * 2 + iz
    e = [P[4] - P[0], P[2] - P[0], P[1] - P[0]]
    axes = [H[:, i] for i in range(3)] + [np.cross(e[i], e[j]) for i, j in ((0, 1), (1, 2), (0, 2))]
    axes += [np.cross(H[:, i], e[j]) for i in range(3) for j in range(3)]
    for a in axes:
        n = np.linalg.norm(a)
        if n < 1e-9:
            continue
        a = a / n
        r = np.abs(H.T @ a).sum() + margin
        pc = c @ a
        pp = P @ a
        if pp.max() < pc - r or pp.min() > pc + r:
            return False
    return True


def tile_matrix(t: dict) -> np.ndarray:
    return np.array(t["transform"], float).reshape(4, 4).T if "transform" in t else np.eye(4)


def traverse(fx: Fetcher, P: np.ndarray, g: dict[str, Any]) -> tuple[list[dict], dict[str, int]]:
    """Selected glb tiles [{url, T}] and stats. JSON sub-tilesets are always fetched (cached).

    Sub-tilesets are fetched in parallel (google.traverse_workers); the tree walk itself runs in this thread. Each
    selected tile gets the path of (content 0 / child 1, index) steps that leads to it, and sorting by that path gives
    exactly the depth-first order of a one-by-one walk: same tiles, same order, same requests."""
    target, margin = g["max_geometric_error_m"], g["margin_m"]
    root, root_url = fx.root()
    sel: list[tuple[tuple, dict]] = []
    stats = {"json": 0, "culled": 0, "max_depth": 0}
    subs: list[tuple[str, np.ndarray, int, tuple]] = []  # sub-tilesets found by the last walk

    def content_uris(t: dict) -> list[str]:
        return [c["uri"] for c in [t.get("content", {})] + t.get("contents", []) if "uri" in c]

    def visit(t: dict, T: np.ndarray, base: str, depth: int, key: tuple) -> None:
        T = T @ tile_matrix(t)
        box = box_of(t["boundingVolume"], T)
        if box is not None and not sat_intersects(*box, P, margin):
            stats["culled"] += 1
            return
        stats["max_depth"] = max(stats["max_depth"], depth)
        kids = t.get("children", [])
        for i, uri in enumerate(content_uris(t)):
            url = urljoin(base, uri)
            if urlparse(url).path.endswith(".json"):
                subs.append((url, T, depth + 1, key + ((0, i),)))
            elif t["geometricError"] <= target or not kids:
                sel.append((key + ((0, i),), {"url": url, "T": T.tolist(), "ge": t["geometricError"]}))
                return
        for j, ch in enumerate(kids):
            visit(ch, T, base, depth + 1, key + ((1, j),))

    def load(url: str) -> dict:
        return json.loads(fx.get(url))

    pending: dict[Future, tuple[str, np.ndarray, int, tuple]] = {}
    with ThreadPoolExecutor(g["traverse_workers"]) as ex:
        def submit() -> None:
            for job in subs:
                pending[ex.submit(load, job[0])] = job
            subs.clear()

        try:
            visit(root["root"], np.eye(4), root_url, 0, ())
            submit()
            while pending:
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for f in sorted(done, key=lambda f: pending[f][3]):  # deterministic walk order within a batch
                    url, T, depth, key = pending.pop(f)
                    sub = f.result()
                    stats["json"] += 1
                    visit(sub["root"], T, url, depth, key)
                submit()
        except BaseException:
            for f in pending:
                f.cancel()
            raise
    sel.sort(key=lambda kv: kv[0])
    return [t for _, t in sel], stats


# --- terrain from LoD2 base heights --------------------------------------------------------------


def terrain(cfg: dict[str, Any], ext: list[float], out: Path) -> dict[str, Any]:
    """Grid of ground height (DHHN2016) from LoD2 building base heights: cell median, holes filled by diffusion."""
    if out.exists():
        d = np.load(out)
        return {k: d[k] for k in d.files}
    tg = cfg["google"]["terrain"]
    prep = importlib.import_module("02_prepare_scene")
    lod2 = path(cfg, "raw") / "lod2"
    idx = json.loads((lod2 / "index.json").read_text("utf-8"))
    pad = tg["pad_m"]
    area = (ext[0] - pad, ext[1] - pad, ext[2] + pad, ext[3] + pad)
    gmls = [lod2 / f"{n}.gml" for n, e in idx.items() if prep.intersects(tuple(e["bbox"]), area)]
    for f in [f for f in gmls if not f.exists()]:  # not downloaded (only touches the pad): holes get filled below
        print(f"  terrain: skip missing {f.name}")
        gmls.remove(f)
    bs = prep.load_buildings(gmls, area, cfg["scene"]["materials"])
    c = tg["cell_m"]
    nx, ny = int(np.ceil((area[2] - area[0]) / c)), int(np.ceil((area[3] - area[1]) / c))
    cells: dict[tuple[int, int], list[float]] = {}
    for b in bs:
        i, j = int((b.centre[0] - area[0]) // c), int((b.centre[1] - area[1]) // c)
        if 0 <= i < nx and 0 <= j < ny:
            cells.setdefault((j, i), []).append(b.base_z)
    z = np.full((ny, nx), np.nan)
    for (j, i), v in cells.items():
        z[j, i] = np.median(v)
    known = ~np.isnan(z)
    fill = np.where(known, z, np.nanmedian(z))
    for _ in range(tg["fill_iter"]):  # harmonic fill of holes (streets, river, parks)
        p = np.pad(fill, 1, mode="edge")
        avg = (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:]) / 4
        fill = np.where(known, z, avg)
    for _ in range(tg["smooth_iter"]):
        p = np.pad(fill, 1, mode="edge")
        fill = (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:] + p[1:-1, 1:-1]) / 5
    d = {"z": fill, "x0": np.float64(area[0]), "y0": np.float64(area[1]), "cell": np.float64(c), "n_buildings": len(bs)}
    np.savez(out, **d)
    return d


def terrain_at(t: dict[str, Any], x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Bilinear ground height at UTM x, y (cell centres; clamped at the edges)."""
    z = t["z"]
    fx = np.clip((x - t["x0"]) / t["cell"] - 0.5, 0, z.shape[1] - 1.001)
    fy = np.clip((y - t["y0"]) / t["cell"] - 0.5, 0, z.shape[0] - 1.001)
    i, j = fx.astype(int), fy.astype(int)
    a, b = fx - i, fy - j
    return (z[j, i] * (1 - a) * (1 - b) + z[j, i + 1] * a * (1 - b) + z[j + 1, i] * (1 - a) * b + z[j + 1, i + 1] * a * b)


# --- glb -> local mesh ---------------------------------------------------------------------------


def node_matrix(n: dict) -> np.ndarray:
    if "matrix" in n:
        return np.array(n["matrix"], float).reshape(4, 4).T
    M = np.eye(4)
    if "scale" in n:
        M = np.diag([*n["scale"], 1.0]) @ M
    if "rotation" in n:
        x, y, z, w = n["rotation"]
        R = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                      [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                      [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
        M = np.block([[R, np.zeros((3, 1))], [np.zeros((1, 3)), np.ones((1, 1))]]) @ M
    if "translation" in n:
        M[:3, 3] += n["translation"]
    return M


GLTF_TYPES = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
GLTF_SIZES = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def glb_parts(data: bytes) -> list[dict]:
    """Triangle primitives of a glb: points (n,3) in glTF space, node matrix M, faces, uv, base colour image bytes.

    Google serves plain accessors here (asset.generator "draco_decoder"); Draco primitives are decoded with DracoPy
    if it is installed (optional, not in requirements)."""
    jl = int.from_bytes(data[12:16], "little")
    gj = json.loads(data[20:20 + jl])
    bin_ = data[20 + jl + 8:]

    def view(i: int) -> bytes:
        bv = gj["bufferViews"][i]
        o = bv.get("byteOffset", 0)
        return bin_[o:o + bv["byteLength"]]

    def accessor(i: int) -> np.ndarray:
        a = gj["accessors"][i]
        dt, k = np.dtype(GLTF_TYPES[a["componentType"]]), GLTF_SIZES[a["type"]]
        bv = gj["bufferViews"][a["bufferView"]]
        raw = view(a["bufferView"])
        o, stride = a.get("byteOffset", 0), bv.get("byteStride", dt.itemsize * k)
        if stride == dt.itemsize * k:
            arr = np.frombuffer(raw, dt, a["count"] * k, o).reshape(a["count"], k)
        else:
            rows = np.frombuffer(raw, np.uint8, a["count"] * stride - (stride - dt.itemsize * k), o)
            arr = np.lib.stride_tricks.as_strided(rows, (a["count"], dt.itemsize * k), (stride, 1)).copy().view(dt)
        if a.get("normalized") and dt.kind in "iu":
            arr = arr.astype(np.float32) / np.iinfo(dt).max
        return arr

    parts = []

    def walk(ni: int, M: np.ndarray) -> None:
        n = gj["nodes"][ni]
        M = M @ node_matrix(n)
        if "mesh" in n:
            for prim in gj["meshes"][n["mesh"]]["primitives"]:
                if prim.get("mode", 4) != 4:
                    continue
                ext = prim.get("extensions", {}).get("KHR_draco_mesh_compression")
                if ext:
                    import DracoPy

                    m = DracoPy.decode(view(ext["bufferView"]))
                    pts, faces = np.asarray(m.points, float), np.asarray(m.faces, np.int32).ravel()
                    uv = np.asarray(m.tex_coord, np.float32) if m.tex_coord is not None and len(m.tex_coord) else None
                else:
                    at = prim["attributes"]
                    pts = accessor(at["POSITION"]).astype(float)
                    faces = (accessor(prim["indices"]).ravel() if "indices" in prim else np.arange(len(pts))).astype(np.int32)
                    uv = accessor(at["TEXCOORD_0"]).astype(np.float32) if "TEXCOORD_0" in at else None
                img = None
                if "material" in prim:
                    tex = gj["materials"][prim["material"]].get("pbrMetallicRoughness", {}).get("baseColorTexture")
                    if tex:
                        im = gj["images"][gj["textures"][tex["index"]]["source"]]
                        img = (view(im["bufferView"]), im.get("mimeType", "image/jpeg"))
                parts.append({"M": M, "points": pts, "faces": faces, "uv": uv, "img": img})
        for c in n.get("children", []):
            walk(c, M)

    for ni in gj["scenes"][gj.get("scene", 0)]["nodes"]:
        walk(ni, np.eye(4))
    return parts


def convert(sel: list[dict], fx: Fetcher, fwd: Any, ter: dict, origin: list[float], mesh_dir: Path,
            params: dict[str, Any], workers: int = 1) -> list[str]:
    """Each selected glb -> mesh_dir/<hash>_<k>.npz (local verts float32, faces, uv) + texture file.
    mesh_dir/params.json = the transform settings used; if they change, everything is converted again.
    Returns the part names in selection order (parts of one glb sorted by name when they were already on disk)."""
    shift = params["shift_m"]
    pf = mesh_dir / "params.json"
    if mesh_dir.exists() and (not pf.exists() or json.loads(pf.read_text("utf-8")) != params):
        for f in mesh_dir.iterdir():
            f.unlink()
    mesh_dir.mkdir(parents=True, exist_ok=True)
    pf.write_text(json.dumps(params), "utf-8")
    have: dict[str, list[str]] = {}  # npz parts already on disk per glb (one listing, not one glob per tile)
    for f in sorted(p.name for p in mesh_dir.glob("*.npz")):
        have.setdefault(f.rsplit("_", 1)[0], []).append(f)

    def one(url: str, T_list: list) -> list[str]:
        stem = fx.cache_path(url).stem
        T = np.array(T_list)
        out = []
        for k, p in enumerate(glb_parts(fx.get(url))):
            M = T @ Y_UP_TO_Z_UP @ p["M"]
            ecef = p["points"] @ M[:3, :3].T + M[:3, 3]
            e, n, h = fwd(ecef[:, 0], ecef[:, 1], ecef[:, 2])
            e, n = np.asarray(e) + shift[0], np.asarray(n) + shift[1]
            z = np.asarray(h) - terrain_at(ter, e, n) + shift[2]
            v = np.stack([e - origin[0], n - origin[1], z], -1).astype(np.float32)
            tex = ""
            if p["img"]:
                ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/ktx2": ".ktx2"}[p["img"][1]]
                tex = f"{stem}_{k}{ext}"
                (mesh_dir / tex).write_bytes(p["img"][0])
            uv = p["uv"] if p["uv"] is not None else np.zeros((len(v), 2), np.float32)
            np.savez(mesh_dir / f"{stem}_{k}.npz", v=v, f=p["faces"], uv=uv, tex=tex)
            out.append(f"{stem}_{k}.npz")
        return out

    # tiles in parallel (google.convert_workers threads: pyproj + numpy release the GIL); each glb once
    todo: dict[str, tuple[str, list]] = {}
    for s in sel:
        stem = fx.cache_path(s["url"]).stem
        if stem not in have and stem not in todo:
            todo[stem] = (s["url"], s["T"])
    with ThreadPoolExecutor(workers) as ex:
        for stem, parts in zip(todo, ex.map(lambda a: one(*a), todo.values())):
            have[stem] = parts
    names = []
    for s in sel:
        names += have[fx.cache_path(s["url"]).stem]
    return names


# --- check: overlay, alignment, preview ---------------------------------------------------------


def read_channel(exr: Path, name: str) -> np.ndarray:
    with OpenEXR.File(str(exr), separate_channels=True) as f:
        for part in f.parts:
            for k, v in part.channels.items():
                if k.endswith(name):
                    return v.pixels.astype(np.float32)
    raise KeyError(f"no {name} in {exr}")


def read_depth(exr: Path) -> np.ndarray:
    return read_channel(exr, "Depth.Z")


def dilate(m: np.ndarray, n: int) -> np.ndarray:
    for _ in range(n):
        p = np.pad(m, 1)
        m = p[1:-1, 1:-1] | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
    return m


def edges(depth: np.ndarray, valid: np.ndarray, jump_m: float) -> np.ndarray:
    d = np.where(valid, depth, np.nan)
    gx = np.abs(np.diff(d, axis=1, append=d[:, -1:]))
    gy = np.abs(np.diff(d, axis=0, append=d[-1:, :]))
    return np.nan_to_num(np.maximum(gx, gy)) > jump_m


def phase_shift(a: np.ndarray, b: np.ndarray) -> tuple[float, float, float]:
    """(dx, dy, peak) such that b(x) ~ a(x - d): shift of b relative to a, sub-pixel."""
    a, b = a.astype(np.float32), b.astype(np.float32)
    win = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1])).astype(np.float32)
    A, B = np.fft.fft2((a - a.mean()) * win), np.fft.fft2((b - b.mean()) * win)
    R = B * np.conj(A)
    r = np.fft.ifft2(R / (np.abs(R) + 1e-9)).real
    py, px = np.unravel_index(np.argmax(r), r.shape)

    def sub(c: int, n: int, line: np.ndarray) -> float:
        l, m, rr = line[(c - 1) % n], line[c], line[(c + 1) % n]
        den = l - 2 * m + rr
        return c + (0.5 * (l - rr) / den if abs(den) > 1e-12 else 0.0)

    dy = sub(py, r.shape[0], r[:, px])
    dx = sub(px, r.shape[1], r[py, :])
    dy = dy - r.shape[0] if dy > r.shape[0] / 2 else dy
    dx = dx - r.shape[1] if dx > r.shape[1] / 2 else dx
    return float(dx), float(dy), float(r.max())


def blur(a: np.ndarray, n: int) -> np.ndarray:
    a = a.astype(np.float32)
    for _ in range(n):
        p = np.pad(a, 1, mode="edge")
        a = (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:] + p[1:-1, 1:-1]) / 5
    return a


def check(cfg: dict[str, Any], s: str, out: Path) -> dict[str, Any]:
    g = cfg["google"]["check"]
    ours_exr, ours_png = path(cfg, "render") / f"{s}.exr", path(cfg, "render") / f"{s}.png"
    gpng, gexr = out / f"{s}.png", out / f"{s}_depth.exr"
    od, gd = read_depth(ours_exr), read_depth(gexr)
    gimg = np.asarray(Image.open(gpng).convert("RGBA"))
    galpha = gimg[..., 3] > 0
    clip = cfg["google"]["check"]["far_m"]
    # buildings only (trees + street objects are ours-invented): our building edges vs Google edges near buildings
    bld = np.isin(np.rint(read_channel(ours_exr, "mat.X")), (2, 3))  # roof, wall (render_square MAT_INDEX)
    near = dilate(bld, g["near_building_px"])
    oe = edges(od, od < clip, g["edge_jump_m"]) & dilate(bld, 1)
    ge = edges(gd, galpha & (gd < clip), g["edge_jump_m"]) & near
    res: dict[str, Any] = {"size_ours": list(od.shape[::-1]), "size_google": list(gd.shape[::-1]), "windows": []}
    # whole image + a grid of windows (local errors show bad transforms better than one global number)
    H, W = od.shape
    n = g["windows"]
    for j in range(n):
        for i in range(n):
            ys, xs = slice(j * H // n, (j + 1) * H // n), slice(i * W // n, (i + 1) * W // n)
            if oe[ys, xs].mean() < 0.005 or ge[ys, xs].mean() < 0.005:
                continue
            dx, dy, pk = phase_shift(blur(oe[ys, xs], g["blur_iter"]), blur(ge[ys, xs], g["blur_iter"]))
            res["windows"].append({"win": [xs.start, ys.start, xs.stop - xs.start, ys.stop - ys.start],
                                   "dx": round(dx, 2), "dy": round(dy, 2), "peak": round(pk, 4)})
    dx, dy, pk = phase_shift(blur(oe, g["blur_iter"]), blur(ge, g["blur_iter"]))
    res["global"] = {"dx": round(dx, 2), "dy": round(dy, 2), "err_px": round(float(np.hypot(dx, dy)), 2), "peak": round(pk, 4)}
    ok = [w for w in res["windows"] if w["peak"] >= g["min_peak"]]
    if ok:
        res["window_median"] = {"dx": float(np.median([w["dx"] for w in ok])), "dy": float(np.median([w["dy"] for w in ok])),
                                "n": len(ok)}
    # overlay: our geometry edges (red) over the Google image
    rgb = gimg[..., :3].copy()
    rgb[~galpha] = (40, 40, 40)
    rgb[oe] = (255, 40, 40)
    Image.fromarray(rgb).save(out / f"{s}_overlay.png")
    # preview crop: ours | Google | overlay, upscaled (nearest)
    x, y, w, h = g["preview_crop"]
    k = g["preview_scale"]
    ours = np.asarray(Image.open(ours_png).convert("RGB"))[y:y + h, x:x + w]
    tiles = [ours, gimg[y:y + h, x:x + w, :3], rgb[y:y + h, x:x + w]]
    strip = np.concatenate([np.pad(t, ((0, 0), (0, 4), (0, 0)), constant_values=255) for t in tiles], 1)
    Image.fromarray(strip).resize((strip.shape[1] * k, strip.shape[0] * k), Image.NEAREST).save(out / f"{s}_preview.png")
    (out / f"{s}_align.json").write_text(json.dumps(res, indent=1), "utf-8")
    return res


# --- main ----------------------------------------------------------------------------------------


def run_blender(blender: str, job: dict, job_path: Path) -> bool:
    job_path.write_text(json.dumps(job, indent=1), "utf-8")
    t0 = time.time()
    r = subprocess.run([blender, "-b", "--factory-startup", "--python-exit-code", "1", "-P", str(BLENDER_SCRIPT), "--",
                        str(job_path)], capture_output=True, text=True)
    print(f"  blender {time.time() - t0:.0f} s")
    if r.returncode != 0:
        print(r.stdout[-3000:], r.stderr[-3000:])
        return False
    return True


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--dry", action="store_true", help="traverse + count tiles only (no .glb downloads)")
    args = ap.parse_args()
    cfg = load_config()
    g = cfg["google"]
    cache_root = ROOT / g["cache_dir"]
    cache = cache_root / "cache"
    st = Path(g["cache_store"]) if g.get("cache_store") else None  # glb/json cache on the SSD (E: HDD was slow);
    if st:                                                           # old HDD files move over on first use
        cache = st / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    out = ROOT / g["out_dir"]
    out.mkdir(parents=True, exist_ok=True)
    fx = Fetcher(g, cache, args.dry)
    if cache != cache_root / "cache":
        fx.old = cache_root / "cache"
    fwd, inv = transformers(g, cache_root / "grids")
    blender = find_blender()
    try:
        for s in resolve_squares(cfg, args):
            done = [out / f"{s}{x}" for x in (".png", "_depth.exr", "_overlay.png")]
            if all(p.exists() for p in done) and not args.force and not args.dry:
                print(f"skip {s} (exists)")
                continue
            frame_file = path(cfg, "render") / f"{s}.json"
            if not frame_file.exists():
                print(f"{s}: no {frame_file.name}, run 03_render.py first")
                return 1
            frame = json.loads(frame_file.read_text("utf-8"))["frame"]
            scene_dir = path(cfg, "scene") / s
            meta = json.loads((scene_dir / "meta.json").read_text("utf-8"))
            sq = cache_root / s
            sq.mkdir(exist_ok=True)
            ter = terrain(cfg, frame["ground_extent"], sq / "terrain.npz")
            z_ref = float(np.median(ter["z"]))
            P = view_volume(cfg, frame, z_ref, inv)
            sel_file = sq / "selection.json"
            if sel_file.exists() and not args.force:
                sel = json.loads(sel_file.read_text("utf-8"))
            else:
                t0 = time.time()
                sel, st = traverse(fx, P, g)
                print(f"{s}: {len(sel)} glb tiles, {st} ({time.time() - t0:.0f} s)")
                ge = sorted({t['ge'] for t in sel})
                print(f"  geometric errors selected: {ge[:3]} .. {ge[-3:]}")
                if args.dry:
                    missing = sum(not fx.cache_path(t["url"]).exists() for t in sel)
                    print(f"  dry: {missing} glb not cached yet; requests this run {fx.run}")
                    continue
                sel_file.write_text(json.dumps(sel), "utf-8")
            if args.dry:
                print(f"{s}: selection cached ({len(sel)} tiles)")
                continue
            missing = [t["url"] for t in sel if not fx.cache_path(t["url"]).exists()]
            if missing:
                print(f"  download {len(missing)} glb")
                with ThreadPoolExecutor(g["workers"]) as ex:
                    list(ex.map(fx.get, missing))
            t0 = time.time()
            mesh_dir = (Path(g["mesh_root"]) / s if g.get("mesh_root") else sq) / "mesh"  # SSD: Blender reads ~2000 small files
            params = {k: g.get(k) for k in ("ecef_crs", "local_crs", "itrf_crs", "itrf_epoch", "shift_m", "terrain")}
            names = convert(sel, fx, fwd, ter, meta["origin"], mesh_dir, params, g["convert_workers"])
            print(f"  {len(names)} mesh parts ({time.time() - t0:.0f} s)")
            if not blender:
                print("Blender not found, run pipeline/00_check_env.py")
                return 1
            job = {"mesh_dir": str(mesh_dir), "parts": names, "frame": frame, "origin": meta["origin"],
                   "samples": cfg["render"]["samples"], "png": str(out / f"{s}.png"), "exr": str(out / f"{s}_depth.exr")}
            if not run_blender(blender, job, sq / "job.json"):
                return 1
            res = check(cfg, s, out)
            print(f"  align: global {res['global']}, windows median {res.get('window_median')}")
    except QuotaStop as e:
        print(f"STOP: {e}")
        return 1
    finally:
        print(f"requests this run: {fx.run}; today: {fx.counts.get(fx.day)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
