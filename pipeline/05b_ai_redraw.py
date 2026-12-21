"""AI map (T5D): Qwen-Image-Edit-2509 redraws a stitched district mosaic (config ai_map.source_style, Z4b)
into the illustrated look of T5C. Writes out/mosaic/<district>_AI.tif (+ .json metrics) for 06_tile.py.

Method (config ai_map):
- overlapping window_px windows spread evenly over the mosaic, drawn in 4 checkerboard rounds (Pixel
  Berlin): a window's already drawn neighbours are pasted in as fixed context (latent noise mask), only
  the rest is drawn; the paste is feathered over blend_px.
- two ComfyUI sessions (16 GB RAM): A = text encoder only, all windows -> conditioning .pt;
  B = diffusion model only, all windows. Custom node comfy/custom_nodes/tf_cond_io.py.
- reference moved by pre_shift_px (Qwen shifts content ~5 px); round-1 windows re-aligned to the input.
- checks per window vs OSM water (from the class_style mosaic) + input edges: invented water / lost
  buildings -> next seed; still invented water -> only those blobs redrawn with prompt_dry; still there ->
  input pixels. Windows without OSM water use prompt_dry from the start (the word "river" makes ponds).
  Water is shifted to one colour (water_rgb) in every window; at the end all OSM water -> water_rgb
  + faint AI ripples (water_final), so the river has one shape and colour.
Work files (big for a city) in ai_map.workdir/<district>/. Skips finished windows unless --force.
District key `ai_base` (#1): the base district's finished windows (its work dir) are replayed onto the canvas as
fixed context at its place in this mosaic; only windows that reach outside it are drawn (checkerboard as usual),
so the base map's AI pixels stay as they are and the new area joins them without a seam. #20: ai_base may be a list
(later bases only fill px the earlier ones left, minus district ai_base_seam_px next to them, which is redrawn);
#24: a base may also only partly overlap this mosaic (neighbour batch): its overlap is used;
district measure_seams overrides ai_map.measure_seams.
#24 T46 (owner: no invented buildings): check() also counts AI buildings where the real data has none (built_mask.guard_alpha
vs the LoD2 mask) -> invented_bldg, a failed check above checks.invented_bldg_max. --redraw <ids>|auto draws windows again
from scratch with the current input (tile + conditioning deleted; auto = finished windows with >= redraw_auto.soil_min of
Z4b soil colour or >= redraw_auto.guard_min invented-building px, e.g. after the soil colour change).
--lora (#16): same run with the trained style LoRA (lora_train.name, from the Modal weights volume / local loras) on top
of Lightning, trigger words before the prompt, no ai_base (all windows drawn), own work dir <district>_<style> and
output out/mosaic/<district>_<lora_train.redraw.styles.AI>.tif (AI stays untouched).
--modal (#3): same run on a Modal cloud GPU (pipeline/modal_redraw.py serve: ComfyUI behind a Modal tunnel, fp8
weights from ai_redraw.modal.weights, conditioning .pt files stay in the container). Needs MODAL_TOKEN_* env vars.
"""
from __future__ import annotations

import io
import json
import math
import os
import shutil
import sys
import time
import uuid
from pathlib import Path
from pathlib import PurePosixPath
from typing import Any

import numpy as np
import pyvips
import requests
from PIL import Image

from built_mask import built_mask, guard_alpha
from common import box_sum, ROOT, base_args, load_config, lora_styles, path, photo_tif, resolve_squares
from qa_t5c_redraw import dilate, edges, shift_px, upload
from tools import comfy_alive, comfy_dir, comfy_url, start_comfy, stop_comfy

Image.MAX_IMAGE_PIXELS = None
Win = dict[str, Any]


# --- small numpy helpers -------------------------------------------------------------------------


def box(m: np.ndarray, r: int) -> np.ndarray:
    """Mean of m over a (2r+1)^2 box (edge padded)."""
    if r <= 0:
        return m.astype(np.float32)
    return box_sum(m, r, "edge") / ((2 * r + 1) ** 2)


def crop(a: np.ndarray, x0: int, y0: int, n: int) -> np.ndarray:
    """n x n crop, edge padded where it leaves the image."""
    h, w = a.shape[:2]
    pad = n + 32
    pw = [(pad, pad), (pad, pad)] + [(0, 0)] * (a.ndim - 2)
    xa, ya = x0 + pad, y0 + pad
    if 0 <= x0 and 0 <= y0 and x0 + n <= w and y0 + n <= h:
        return a[y0:y0 + n, x0:x0 + n].copy()
    return np.pad(a, pw, mode="edge")[ya:ya + n, xa:xa + n].copy()


def ramp(n: int, f: int) -> np.ndarray:
    d = np.arange(n, dtype=np.float32)
    d = np.minimum(d, n - 1 - d) + 0.5
    return np.minimum(d, f) / f


# --- windows -------------------------------------------------------------------------------------


def windows(cfg: dict[str, Any], w: int, h: int) -> list[Win]:
    m = cfg["ai_map"]
    n, ov = m["window_px"], m["min_overlap_px"]

    def pos(size: int) -> list[int]:
        k = max(1, math.ceil((size - n) / (n - ov)) + 1)
        return [0] if k == 1 else [round(i * (size - n) / (k - 1)) for i in range(k)]

    xs, ys = pos(w), pos(h)
    rounds = [tuple(r) for r in m["rounds"]]
    out = [{"id": f"c{c}_r{r}", "col": c, "row": r, "x0": x, "y0": y, "round": rounds.index((c % 2, r % 2))}
           for r, y in enumerate(ys) for c, x in enumerate(xs)]
    for i, wi in enumerate(out):
        wi["index"] = i
    return sorted(out, key=lambda q: (q["round"], q["index"]))


# --- checks + fixes ------------------------------------------------------------------------------


def green_px(img: np.ndarray, c: dict[str, Any]) -> np.ndarray:
    """#24 tree / lawn green: Oklab a below checks.green_a_max (the AI draws trees pale yellow-green, so an RGB
    G-R rule missed them; Oklab a keeps them and drops to ~0 where the AI drew a town over the forest)."""
    x = img.astype(np.float32) / 255.0
    lin = np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)
    lms = np.cbrt(lin @ np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
                                  [0.0883024619, 0.2817188376, 0.6299787005]], np.float32).T)
    a = lms @ np.array([1.9779984951, -2.4285922050, 0.4505937099], np.float32)
    return a < c["green_a_max"]


def water_mask(img: np.ndarray, c: dict[str, Any]) -> np.ndarray:
    a = img.astype(np.int16)
    m = (a[..., 2] - a[..., 0] >= c["b_minus_r"]) & (a[..., 2] - a[..., 1] >= c["b_minus_g"])
    return m & (box(m, c["density_r"]) >= c["density"])


def check(inp: np.ndarray, out: np.ndarray, cls: np.ndarray, regen: np.ndarray, cfg: dict[str, Any],
          bm: np.ndarray | None = None) -> dict:
    c = cfg["ai_map"]["checks"]
    wo, wi = water_mask(out, c["water_out"]), water_mask(cls, c["water_in"])
    invented = wo & ~(box(wi, c["water_tol_px"]) > 0) & regen
    nreg = max(int(regen.sum()), 1)
    a = cfg["ai_redraw"]
    ei = edges(Image.fromarray(inp), a["edge_top_frac"])
    eo = dilate(edges(Image.fromarray(out), a["edge_top_frac"]), a["edge_tol_px"])
    b = c["edge_block_px"]
    lost = total = 0
    for y in range(0, inp.shape[0] - b + 1, b):
        for x in range(0, inp.shape[1] - b + 1, b):
            if regen[y:y + b, x:x + b].mean() < 0.5:
                continue
            e = ei[y:y + b, x:x + b]
            if e.mean() < c["edge_block_min"]:
                continue
            total += 1
            lost += (e & eo[y:y + b, x:x + b]).sum() / e.sum() < c["edge_block_recall"]
    inv, lb = invented.sum() / nreg, lost / max(total, 1)
    green_in = float((green_px(inp, c) & regen).sum() / nreg)
    green_out = float((green_px(out, c) & regen).sum() / nreg)
    # #24 forest: the AI may draw a whole town over dense tree canopy -> a window must keep most of its green
    need = c.get("green_keep_min", 0) * green_in if green_in >= c.get("green_in_min", 1.0) else 0.0
    green_loss = max(0.0, need - green_out) / need if need > 0 else 0.0
    ib = float(((guard_alpha(out, bm, cfg["ai_recolour"]["guard"], wi) > 0.5) & regen).sum() / nreg) if bm is not None else 0.0
    ib_max = c.get("invented_bldg_max", 1.0)
    bk = c.get("blank")   # #24 round 4: blank paper (dense pure white) where the input has a drawing that is not white ->
    blank = 0.0           # 05c turned it into a flat grey box (Main riverbank)
    if bk:
        r = bk["r"]
        wo_ = box_sum((out.min(-1) >= bk["min_rgb"]).astype(np.float32), r, "edge") >= bk["share"] * (2 * r + 1) ** 2
        blank = float((wo_ & regen & (inp.max(-1) > 8) & (inp.min(-1) < bk["min_rgb"] - 30)).sum() / nreg)
    bmax = bk["max"] if bk else 1.0
    return {"invented_water": round(float(inv), 4), "lost_blocks": round(float(lb), 3),
            "green_in": round(green_in, 3), "green_out": round(green_out, 3), "green_ok": green_loss == 0,
            "invented_bldg": round(ib, 4), "blank": round(blank, 4),
            "ok": bool(inv <= c["invented_water_max"] and lb <= c["lost_blocks_max"] and green_loss == 0 and ib <= ib_max
                       and blank <= bmax),
            "score": float(inv / c["invented_water_max"] + lb / c["lost_blocks_max"] + 4 * green_loss + ib / ib_max
                           + 4 * blank / bmax),
            "_invented": invented}


def fix_water(inp: np.ndarray, out: np.ndarray, cls: np.ndarray, regen: np.ndarray, invented: np.ndarray,
              cfg: dict[str, Any], replace_invented: bool) -> tuple[np.ndarray, dict]:
    m = cfg["ai_map"]
    c = m["checks"]
    o = out.astype(np.float32)
    info: dict[str, Any] = {}
    if replace_invented and invented.any():  # fallback: input pixels where the AI made up water
        w = box(box(invented, 4) > 0, 4)[..., None]
        o = o * (1 - w) + inp.astype(np.float32) * w
        info["invented_replaced_px"] = int(invented.sum())
    core = (box(water_mask(cls, c["water_in"]), 3) >= 0.999) & regen
    if core.any():
        t = np.array(m["water_rgb"], np.float32)
        a = o.astype(np.int16)
        like = core & (a[..., 2] - a[..., 0] >= 5)
        if like.sum() > 200:
            mean = o[like].mean(0)
            o[like] = o[like] - mean + t
            info["water_mean_before"] = [round(float(v)) for v in mean]
        land = core & ~like
        dense = land & (box(land, 7) >= m["water_fill_density"])
        o[dense] = t
        info["water_filled_px"] = int(dense.sum())
    return np.clip(o + 0.5, 0, 255).astype(np.uint8), info


def osm_water(canvas: np.ndarray, cls: np.ndarray, src: np.ndarray, cfg: dict[str, Any]) -> np.ndarray:
    """Whole-mosaic pass: water -> water_rgb + a little of the AI's ripple texture. Same river shape + colour
    everywhere, so no water seams between windows. Water = OSM water (class mosaic) + the source's water
    colour near it (our bridges/banks differ a bit from the Google geometry the AI follows)."""
    m = cfg["ai_map"]
    w = m["water_final"]
    h = canvas.shape[0]
    st = m.get("water_stripe_px", 0)
    if st and h > st:   # #24 round 4c: big mosaics (seam_s 45k x 16k) ran out of RAM -> row stripes with context
        ov = max(w["near_px"], 7) + w["erode_px"] + w["feather_px"] + 16 + 4
        out = np.empty_like(canvas)
        for y0 in range(0, h, st):
            y1 = min(h, y0 + st)
            a, b = max(0, y0 - ov), min(h, y1 + ov)
            out[y0:y1] = osm_water(np.asarray(canvas[a:b]), np.asarray(cls[a:b]), np.asarray(src[a:b]),
                                   {**cfg, "ai_map": {**m, "water_stripe_px": 0}})[y0 - a:y1 - a]
        return out
    osm = water_mask(cls, m["checks"]["water_in"])
    zw = (src == np.array(w["src_rgb"], np.uint8)).all(-1)
    zw &= (box(zw, 7) >= 0.6) & (box(osm, w["near_px"]) > 0)
    core = box(osm | zw, w["erode_px"]) >= 0.999
    a = box(core, w["feather_px"])[..., None]
    o = canvas.astype(np.float32)
    lum = o.mean(-1, keepdims=True)
    tex = np.clip((lum - box(lum[..., 0], 15)[..., None]) * w["texture"], -w["texture_max"], w["texture_max"])
    water = np.array(m["water_rgb"], np.float32) + tex
    return np.clip(o * (1 - a) + water * a + 0.5, 0, 255).astype(np.uint8)


# --- ComfyUI -------------------------------------------------------------------------------------


def install_node(cfg: dict[str, Any]) -> None:
    src = ROOT / cfg["ai_map"]["custom_node"]
    dst = comfy_dir(cfg) / "ComfyUI" / "custom_nodes" / src.name
    if not dst.exists() or dst.read_bytes() != src.read_bytes():
        shutil.copyfile(src, dst)


def submit(cfg: dict[str, Any], graph: dict[str, Any]) -> dict[str, Any]:
    url = comfy_url(cfg)
    r = requests.post(url + "/prompt", json={"prompt": graph, "client_id": uuid.uuid4().hex})
    if r.status_code != 200:
        raise SystemExit(f"/prompt rejected: {r.text[:2000]}")
    pid = r.json()["prompt_id"]
    deadline = time.time() + cfg["comfy"]["job_timeout_s"]
    while time.time() < deadline:
        hist = requests.get(f"{url}/history/{pid}", timeout=30).json().get(pid, {})
        st = hist.get("status", {})
        if st.get("completed"):
            return hist
        if st.get("status_str") == "error":
            raise SystemExit(f"job failed: {json.dumps(st, indent=1)[:3000]}")
        time.sleep(0.25)
    raise TimeoutError("ComfyUI job timed out")


def free_ram_gb() -> float:
    """Available physical RAM (Windows API; elsewhere /proc/meminfo)."""
    if sys.platform == "win32":
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (k, ctypes.c_ulonglong) for k in ("tot", "avail", "ptot", "pavail", "vtot", "vavail", "xavail")]
        m = MS()
        m.len = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.avail / 1e9
    return int(next(ln for ln in open("/proc/meminfo") if ln.startswith("MemAvailable")).split()[1]) / 1e6


def wait_resources(cfg: dict[str, Any]) -> None:
    """#24 local runs: before each job wait until RAM + disk are free enough (ai_map.local_guard)."""
    g = cfg["ai_map"].get("local_guard")
    if not g or cfg.get("_modal"):
        return
    freed = False
    while True:
        ram = free_ram_gb()
        alive = comfy_alive(cfg)
        need = g["min_free_ram_gb_comfy"] if alive else g["min_free_ram_gb"]
        low = [f"{d} {shutil.disk_usage(d).free / 1e9:.1f} GB" for d in g["disks"]
               if shutil.disk_usage(d).free / 1e9 < g["min_free_disk_gb"]]
        if ram >= need and not low:
            return
        if alive and ram < need and not freed:
            # #24 round 4c: ComfyUI's own cache can hold ~10 GB, so free RAM never reaches the bar (self-deadlock):
            # ask it to drop cached memory (models stay), then measure again
            try:
                requests.post(f"{comfy_url(cfg)}/free", json={"free_memory": True, "unload_models": False}, timeout=30)
                print("  RAM short: asked ComfyUI to free its cache", flush=True)
            except requests.RequestException as e:
                print(f"  ComfyUI /free failed: {e}", flush=True)
            freed = True
            time.sleep(10)
            continue
        print(f"  waiting {g['wait_s']} s: free RAM {ram:.1f} GB, low disk {low}", flush=True)
        time.sleep(g["wait_s"])


class Session:
    """ComfyUI that restarts itself if it dies (counts crashes)."""

    def __init__(self, cfg: dict[str, Any], log: Path) -> None:
        self.cfg, self.log, self.proc, self.crashes, self.starts = cfg, log, None, 0, []

    def ensure(self) -> None:
        if comfy_alive(self.cfg):
            return
        if self.cfg.get("_modal"):
            raise requests.ConnectionError("Modal ComfyUI does not answer")
        if self.proc is not None:
            self.crashes += 1
            stop_comfy(self.proc)
        t = time.time()
        log = self.log.with_name(f"{self.log.stem}_{len(self.starts)}.log")
        self.proc = start_comfy(self.cfg, log=log, extra=self.cfg["ai_map"]["comfy_args"])
        self.starts.append(round(time.time() - t, 1))

    def run(self, make: Any) -> dict[str, Any]:
        for k in range(3):
            wait_resources(self.cfg)
            self.ensure()
            try:
                return submit(self.cfg, make())
            except (requests.ConnectionError, requests.Timeout):
                print("  ComfyUI died, restarting", flush=True)
                time.sleep(3)
        raise RuntimeError("ComfyUI keeps dying")

    def free(self) -> None:
        """Unload all models (text encoder done -> room for the diffusion model)."""
        if comfy_alive(self.cfg) and not self.cfg.get("_modal"):  # Modal L40S: both fit
            requests.post(comfy_url(self.cfg) + "/free", json={"unload_models": True, "free_memory": True}, timeout=60)
            time.sleep(2)

    def close(self) -> None:
        if self.proc is not None:
            stop_comfy(self.proc)


def graph(cfg: dict[str, Any], key: str) -> dict[str, Any]:
    return json.loads((ROOT / cfg["ai_map"][key]).read_text("utf-8"))


def modal_names(cfg: dict[str, Any]) -> dict[str, str]:
    return {k: PurePosixPath(v[1]).name for k, v in cfg["ai_redraw"]["modal"]["weights"].items()}


def encode_graph(cfg: dict[str, Any], img: str, out_pt: Path, prompt: str) -> dict[str, Any]:
    a = cfg["ai_redraw"]
    g = graph(cfg, "encode_workflow")
    g["clip"]["inputs"]["clip_name"] = a["clip"]
    if cfg.get("_modal"):  # fp8 safetensors instead of GGUF (same model)
        g["clip"] = {"class_type": "CLIPLoader", "inputs": {"clip_name": modal_names(cfg)["text_encoders"], "type": "qwen_image"}}
    g["vae"]["inputs"]["vae_name"] = a["vae"]
    g["img"]["inputs"]["image"] = img
    g["pos"]["inputs"]["prompt"] = (f"{cfg['lora']['trigger']}. " if cfg.get("_lora") else "") + a[prompt]
    g["save"]["inputs"]["path"] = str(out_pt)
    return g


def sample_graph(cfg: dict[str, Any], cond: Path, canvas: str, mask: str, seed: int, denoise: float) -> dict:
    a = cfg["ai_redraw"]
    g = graph(cfg, "sample_workflow")
    g["unet"]["inputs"]["unet_name"] = a["unet"]
    g["lora"]["inputs"]["lora_name"] = a["lora"]
    g["vae"]["inputs"]["vae_name"] = a["vae"]
    if cfg.get("_modal"):
        w = modal_names(cfg)
        g["unet"] = {"class_type": "UNETLoader", "inputs": {"unet_name": w["diffusion_models"], "weight_dtype": "default"}}
        g["lora"]["inputs"]["lora_name"] = w["loras"]
    g["shift"]["inputs"]["shift"] = a["shift"]
    if cfg.get("_lora"):  # #16 style LoRA on top of Lightning
        lt = cfg["lora_train"]
        g["lora2"] = {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": ["lora", 0], "lora_name": f"{lt['name']}.safetensors", "strength_model": lt["redraw"]["strength"]}}
        g["shift"]["inputs"]["model"] = ["lora2", 0]
    g["pos"]["inputs"]["path"] = str(cond)
    g["img"]["inputs"]["image"] = canvas
    g["mask"]["inputs"]["image"] = mask
    g["sample"]["inputs"].update(seed=seed, steps=a["steps"], denoise=denoise)
    return g


def fetch(cfg: dict[str, Any], hist: dict[str, Any]) -> np.ndarray:
    img = hist["outputs"]["out"]["images"][0]
    r = requests.get(comfy_url(cfg) + "/view", params=img, timeout=60)
    return np.asarray(Image.open(io.BytesIO(r.content)).convert("RGB"))


def save_png(a: np.ndarray, p: Path) -> Path:
    Image.fromarray(a).save(p)
    return p


def up(cfg: dict[str, Any], p: Path) -> str:
    """Upload inside the job builder: a restarted ComfyUI has lost its temp uploads."""
    return upload(comfy_url(cfg), p)


# --- main ----------------------------------------------------------------------------------------


def paste(canvas: np.ndarray, known: np.ndarray, wi: Win, out: np.ndarray, regen: np.ndarray, blend: int) -> None:
    n = out.shape[0]
    x0, y0 = wi["x0"], wi["y0"]
    k = known[y0:y0 + n, x0:x0 + n]
    w = np.where(k, box(regen, blend // 2), 1.0)[..., None]
    c = canvas[y0:y0 + n, x0:x0 + n].astype(np.float32)
    canvas[y0:y0 + n, x0:x0 + n] = np.clip(c * (1 - w) + out * w + 0.5, 0, 255).astype(np.uint8)
    known[y0:y0 + n, x0:x0 + n] = True


def overlap_diffs(wins: list[Win], tiles: dict[str, np.ndarray]) -> list[float]:
    return [d for _, _, d in overlap_pairs(wins, tiles)]


def overlap_pairs(wins: list[Win], tiles: dict[str, np.ndarray]) -> list[tuple[str, str, float]]:
    out = []
    for i, a in enumerate(wins):
        for b in wins[i + 1:]:
            if a["id"] not in tiles or b["id"] not in tiles:
                continue
            n = tiles[a["id"]].shape[0]
            ox0, oy0 = max(a["x0"], b["x0"]), max(a["y0"], b["y0"])
            ox1, oy1 = min(a["x0"], b["x0"]) + n, min(a["y0"], b["y0"]) + n
            if ox1 - ox0 < 32 or oy1 - oy0 < 32:
                continue
            ca = tiles[a["id"]][oy0 - a["y0"]:oy1 - a["y0"], ox0 - a["x0"]:ox1 - a["x0"]].astype(np.float32)
            cb = tiles[b["id"]][oy0 - b["y0"]:oy1 - b["y0"], ox0 - b["x0"]:ox1 - b["x0"]].astype(np.float32)
            out.append((a["id"], b["id"], round(float(np.abs(ca - cb).mean()), 2)))
    return out


def naive_blend(wins: list[Win], tiles: dict[str, np.ndarray], h: int, w: int, feather: int) -> np.ndarray:
    acc = np.zeros((h, w, 3), np.float32)
    ws = np.zeros((h, w), np.float32)
    for wi in wins:
        t = tiles[wi["id"]]
        n = t.shape[0]
        r = ramp(n, feather)
        wt = r[:, None] * r[None, :]
        y0, x0 = wi["y0"], wi["x0"]
        acc[y0:y0 + n, x0:x0 + n] += t * wt[..., None]
        ws[y0:y0 + n, x0:x0 + n] += wt
    return (acc / np.maximum(ws, 1e-6)[..., None] + 0.5).astype(np.uint8)


def base_canvas(cfg: dict[str, Any], base: str) -> tuple[np.ndarray, np.ndarray, list[int]]:
    """Cached replay (#24 round 4): the replay of a big base (+ its own bases) read ~20 GB and took 30+ min per run.
    Cache in <workdir>/_basecache/<base>.* keyed by the mtimes of its meta, tiles dir and source mosaics."""
    m = cfg["ai_map"]
    mos = path(cfg, "mosaic")
    cd = Path(m["workdir"]) / "_basecache"
    work = Path(m["workdir"]) / base

    def sig(b: str, seen: set[str]) -> list[Any]:
        if b in seen:
            return []
        seen.add(b)
        wb = Path(m["workdir"]) / b
        out = [b, (wb / "meta.json").stat().st_mtime_ns, (wb / "tiles").stat().st_mtime_ns,
               max(f.stat().st_mtime_ns for f in (wb / "tiles").glob("*.png")),
               (mos / f"{b}_{m['source_style']}.tif").stat().st_mtime_ns, bool(m.get("base_cover_only"))]
        for bb in base_list(cfg, b):
            out += sig(bb, seen)
        return out
    cd.mkdir(parents=True, exist_ok=True)
    kf, cf, nf, of = cd / f"{base}.key", cd / f"{base}_canvas.npy", cd / f"{base}_known.npy", cd / f"{base}_origin.json"
    try:
        key = json.dumps(sig(base, set()))
    except FileNotFoundError as e:   # #37: base's source mosaics are gone (2026-12-20 data loss) -> the cache is all there is
        if cf.exists() and nf.exists() and of.exists():
            print(f"ai_base {base}: sources missing ({Path(str(e.filename)).name}) -> cached replay as is", flush=True)
            return np.load(cf), np.load(nf), json.loads(of.read_text("utf-8"))
        raise
    if kf.exists() and kf.read_text("utf-8") == key and cf.exists() and nf.exists() and of.exists():
        print(f"ai_base {base}: cached replay", flush=True)
        return np.load(cf), np.load(nf), json.loads(of.read_text("utf-8"))
    canvas, known, origin = base_canvas_build(cfg, base)
    np.save(cf, canvas)
    np.save(nf, known)
    of.write_text(json.dumps(origin), "utf-8")
    kf.write_text(key, "utf-8")
    return canvas, known, origin


def base_canvas_build(cfg: dict[str, Any], base: str) -> tuple[np.ndarray, np.ndarray, list[int]]:
    """Replay the base district's AI windows (same pastes as its run) -> canvas before the water pass, known mask,
    and its mosaic origin_px (global image). #20: a base that has its own ai_base gets that replayed first (its
    meta lists those windows with base=True and they have no tiles of their own)."""
    m = cfg["ai_map"]
    n, blend = m["window_px"], m["blend_px"]
    mos = path(cfg, "mosaic")
    src = np.asarray(Image.open(mos / f"{base}_{m['source_style']}.tif").convert("RGB"))
    work = Path(m["workdir"]) / base
    bmeta = json.loads((work / "meta.json").read_text("utf-8"))
    bwins = bmeta["windows"]
    origin = json.loads((mos / f"{base}_{m['source_style']}.json").read_text("utf-8"))["origin_px"]
    if "origin_px" in bmeta and bmeta["origin_px"] != origin:  # #24: mosaic re-cut (05e) after the run: windows
        (rx, ry), (rw, rh) = bmeta["origin_px"], bmeta["size_px"]  # are in the run's frame -> replay there
        fr = np.zeros((rh, rw, 3), np.uint8)
        ox, oy = origin[0] - rx, origin[1] - ry
        sh, sw = src.shape[:2]
        xa, ya, xb, yb = max(ox, 0), max(oy, 0), min(ox + sw, rw), min(oy + sh, rh)
        fr[ya:yb, xa:xb] = src[ya - oy:yb - oy, xa - ox:xb - ox]
        src, origin = fr, [rx, ry]
    h, w = src.shape[:2]
    canvas, known = src.copy(), np.zeros((h, w), bool)
    place_bases(cfg, canvas, known, origin, base_list(cfg, base))
    for wi in bwins:
        if wi.get("base") or wi.get("empty"):  # #24: union-crop base: empty (black) windows were never drawn
            continue
        x0, y0 = wi["x0"], wi["y0"]
        k = known[y0:y0 + n, x0:x0 + n]
        regen = ~(box(k, blend) >= 0.999) if k.any() else np.ones((n, n), bool)
        out = np.asarray(Image.open(work / "tiles" / f"{wi['id']}.png").convert("RGB"))
        paste(canvas, known, wi, out, regen, blend)
    cov = json.loads((mos / f"{base}_{m['source_style']}.json").read_text("utf-8")).get("cover_px")
    if cov and m.get("base_cover_only", False):   # #24 round 4: only the base's own area is fixed context; its windows
        cm = np.zeros((h, w), bool)                # paint blank paper over the black outside it (Main riverbank box)
        cx, cy = json.loads((mos / f"{base}_{m['source_style']}.json").read_text("utf-8"))["origin_px"]
        dx, dy = cx - origin[0], cy - origin[1]
        for a, b, c, e in cov:
            cm[max(0, b + dy):max(0, e + dy), max(0, a + dx):max(0, c + dx)] = True
        known &= cm
    return canvas, known, origin


def base_list(cfg: dict[str, Any], district: str) -> list[str]:
    """District key ai_base as a list (#20: one name or a list of names)."""
    b = cfg["districts"][district].get("ai_base") or []
    return [b] if isinstance(b, str) else list(b)


def place_bases(cfg: dict[str, Any], canvas: np.ndarray, known: np.ndarray, origin: list[int], bases: list[str],
                seam_px: int = 0) -> None:
    """Put the bases' finished AI px onto this canvas (origin_px = its place in the global image), in order.
    A later base only fills px no earlier base has, and not within seam_px of them (that band is redrawn with
    both sides as context: #20 lora_test was drawn without test)."""
    h, w = known.shape
    for b in bases:
        bc, bk, bo = base_canvas(cfg, b)
        bx, by = bo[0] - origin[0], bo[1] - origin[1]
        bh, bw = bc.shape[:2]
        # #24: a neighbour batch's mosaic only partly overlaps this one -> use the overlap (was: must lie inside)
        x0, y0, x1, y1 = max(bx, 0), max(by, 0), min(bx + bw, w), min(by + bh, h)
        if x0 >= x1 or y0 >= y1:
            print(f"ai_base {b}: no overlap with this mosaic", flush=True)
            continue
        bc, bk = bc[y0 - by:y1 - by, x0 - bx:x1 - bx], bk[y0 - by:y1 - by, x0 - bx:x1 - bx]
        old = known[y0:y1, x0:x1]
        take = bk & ~old
        if seam_px and old.any():
            take &= ~(box(old, seam_px) > 0)
        canvas[y0:y1, x0:x1][take] = bc[take]
        known[y0:y1, x0:x1] |= take
        print(f"ai_base {b}: at ({bx}, {by}), {int(take.sum())} px taken", flush=True)


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--limit", type=int, default=0, help="only the first N windows (test)")
    ap.add_argument("--modal", action="store_true", help="run ComfyUI on a Modal cloud GPU (tunnel)")
    ap.add_argument("--redo-green", action="store_true", help="#24: redraw finished windows that fail the green check")
    ap.add_argument("--lora", action="store_true", help="#16: with the style LoRA -> lora_train.redraw.styles.AI")
    ap.add_argument("--redraw", default="", help="#24 T46: comma list of window ids, or auto, drawn again from scratch with "
                    "the current input (tile + conditioning deleted, normal tries)")
    ap.add_argument("--redo", default="", help="#24: comma list of window ids (e.g. c1_r7) drawn again with the forest "
                    "prompt + its seeds (a bad window the checks let through: flat paper patch, town over forest)")
    ap.add_argument("--late", action="store_true", help="#24 round 4: the --redraw / --redo windows are drawn after all others "
                    "with every neighbour as fixed context and a wide feather (ai_map.late_blend_px): no box edge, colours "
                    "continue the neighbours. Kept in meta (tiles.<id>.late), so later runs paste them last too")
    ap.add_argument("--attempts", default="", help="#24 round 4: comma list of seed offsets for this run (e.g. 0 = one try; "
                    "forest tries still follow when the green check fails)")
    ap.add_argument("--out-style", default="", help="#24 round 4c: write to work dir <d>_<this> + <d>_<this>.tif (variant tests; "
                    "copy the district's work dir there first)")
    ap.add_argument("--denoise", type=float, default=1.0, help="#24 round 4c: denoise of the sampled tries")
    ap.add_argument("--redo-prompt", default="", help="#24 QC: prompt key for the --redo tries instead of ai_map.forest_prompt "
                    "(e.g. prompt_field for fake houses on farmland)")
    args = ap.parse_args()
    if not args.district:
        print("05b_ai_redraw needs --district (works on a stitched mosaic)")
        return 1
    cfg = load_config()
    if args.redo_prompt:
        cfg["ai_map"]["forest_prompt"] = args.redo_prompt
    if args.out_style:
        cfg["ai_map"]["out_style"] = args.out_style
    if args.attempts:
        cfg["districts"][args.district]["ai_attempts"] = [int(v) for v in args.attempts.split(",")]
    if args.lora:
        cfg["_lora"] = True
        cfg["ai_map"]["out_style"] = lora_styles(cfg)["AI"]
        cfg["ai_map"]["measure_seams"] = cfg["lora_train"]["redraw"]["measure_seams"]
    if not args.modal:
        return run(cfg, args)
    import modal

    st = cfg["districts"][args.district].get("modal_serve_timeout_s")  # #17: tighter hard stop (GPU bill) for small runs
    if st:
        os.environ["TF_MODAL_SERVE_TIMEOUT_S"] = str(st)
    from modal_redraw import app, serve
    t0 = time.time()
    with modal.enable_output(), app.run(), modal.Dict.ephemeral() as state:
        call = serve.spawn(state)
        while "url" not in state:
            if time.time() - t0 > 900:
                raise TimeoutError("Modal ComfyUI did not start")
            time.sleep(2)
        cfg["comfy"]["url"], cfg["_modal"] = state["url"], True
        print(f"Modal ComfyUI at {state['url']} after {time.time() - t0:.0f} s", flush=True)
        try:
            return run(cfg, args)
        finally:
            state["stop"] = True
            try:
                call.get(timeout=120)
            except Exception as e:  # noqa: BLE001  (timeout / cancelled: make sure the GPU stops)
                print("serve end:", e)
                call.cancel()
            print(f"Modal wall time {time.time() - t0:.0f} s")


def run(cfg: dict[str, Any], args: Any) -> int:
    resolve_squares(cfg, args)
    m = cfg["ai_map"]
    n, blend = m["window_px"], m["blend_px"]
    mos = path(cfg, "mosaic")
    src_tif = mos / f"{args.district}_{m['source_style']}.tif"
    cls_tif = mos / f"{args.district}_{m['class_style']}.tif"
    for p in (src_tif, cls_tif):
        if not p.exists():
            print(f"missing {p}: run 05_stitch.py --district {args.district} --style ...")
            return 1
    pic = photo_tif(cfg, args.district)   # #24 round 4: deslated photo (05a) when there is one
    print(f"input picture {pic.name}", flush=True)
    src = np.asarray(Image.open(pic).convert("RGB"))
    cls = np.asarray(Image.open(cls_tif).convert("RGB"))
    h, w = src.shape[:2]
    wins = windows(cfg, w, h)
    if args.limit:
        wins = wins[: args.limit]
    # #1 ai_base: base district's finished AI pixels = fixed context; windows fully inside it are not drawn
    canvas = src.copy()
    known = np.zeros((h, w), bool)
    dcfg = cfg["districts"][args.district]
    base = [] if cfg.get("_lora") else base_list(cfg, args.district)
    if base:
        so = json.loads((mos / f"{args.district}_{m['source_style']}.json").read_text("utf-8"))["origin_px"]
        place_bases(cfg, canvas, known, so, base, dcfg.get("ai_base_seam_px", 0))
        for wi in wins:
            k = known[wi["y0"]:wi["y0"] + n, wi["x0"]:wi["x0"] + n]
            wi["base"] = bool((box(k, blend) >= 0.999).all())
        print(f"ai_base {base}: {sum(wi['base'] for wi in wins)} of {len(wins)} windows taken from them")
    cover = json.loads((mos / f"{args.district}_{m['source_style']}.json").read_text("utf-8")).get("cover_px")
    if cover:  # #24 union-crop mosaic: windows that touch no square's px stay black (not drawn)
        cm = np.zeros((h, w), bool)
        for a, b, c, d in cover:
            cm[b:d, a:c] = True
        for wi in wins:
            wi["empty"] = not cm[wi["y0"]:wi["y0"] + n, wi["x0"]:wi["x0"] + n].any()
        del cm
        print(f"cover: {sum(wi['empty'] for wi in wins)} of {len(wins)} windows empty (black), not drawn")
    draw = [wi for wi in wins if not wi.get("base") and not wi.get("empty")]
    bmask = built_mask(cfg, args.district) if m["checks"].get("invented_bldg_max") is not None and not cfg.get("_lora") else None
    ost = m["out_style"]
    work = Path(m["workdir"]) / (args.district if ost == "AI" else f"{args.district}_{ost}")
    for sub in ("in", "cond", "raw", "tiles", "indep", "logs"):
        (work / sub).mkdir(parents=True, exist_ok=True)
    if m.get("mmap_px", 0) and h * w >= m["mmap_px"] and not cfg.get("_modal"):
        # #24 local run on a big mosaic: the arrays live in files on the work drive (memory-mapped), so ComfyUI gets
        # the RAM (16 GB PC: ComfyUI ran out of RAM next to ~2.5 GB of mosaic arrays)
        def mm(a: np.ndarray, name: str, mode: str) -> np.ndarray:
            f = work / f"_{name}.npy"
            np.save(f, a)
            return np.load(f, mmap_mode=mode)
        src, cls, canvas = mm(src, "src", "r"), mm(cls, "cls", "r"), mm(canvas, "canvas", "r+")
        print(f"mosaic arrays memory-mapped in {work}", flush=True)
    if args.force:
        for sub in ("cond", "raw", "tiles", "indep"):
            for f in (work / sub).iterdir():
                f.unlink()
    meta_p = work / "meta.json"
    meta: dict[str, Any] = json.loads(meta_p.read_text("utf-8")) if meta_p.exists() and not args.force else {}
    meta.setdefault("tiles", {})
    if args.redo_green:  # #24: windows whose kept try fails the green check (town over forest) are drawn again
        ck = m["checks"]
        redo = []
        for tid in meta["tiles"]:  # measured again on the files (the stored numbers may use an older rule)
            tp, ip, mp = work / "tiles" / f"{tid}.png", work / "in" / f"{tid}_canvas.png", work / "in" / f"{tid}_mask.png"
            t = meta["tiles"][tid]
            op = tp if tp.exists() else work / "raw" / f"{tid}_a{t['chosen']}.png"  # tile already deleted: its try
            if not op.exists() or not ip.exists():
                continue  # nothing to judge: drawn again the normal way
            rg = np.asarray(Image.open(mp).convert("L")) > 127
            nr = max(int(rg.sum()), 1)
            gi = float((green_px(np.asarray(Image.open(ip).convert("RGB")), ck) & rg).sum() / nr)
            go = float((green_px(np.asarray(Image.open(op).convert("RGB")), ck) & rg).sum() / nr)
            if gi >= ck["green_in_min"] and go < ck["green_keep_min"] * gi:
                redo.append(tid)
                tp.unlink(missing_ok=True)
        print(f"redo green: {len(redo)} windows {redo}", flush=True)
        args.redo_set = set(redo)
    if args.redraw:  # #24 T46: windows drawn again from scratch (new input, e.g. soil colour): tile + conditioning go
        if args.redraw == "auto":
            ra, g = m["redraw_auto"], cfg["ai_recolour"]["guard"]
            soil = np.array([[int(h[i:i + 2], 16) for i in (1, 3, 5)]
                             for h in cfg["style"]["variants"]["Z4b"]["z4"]["soil"]["map"].values()], np.uint8)
            ids = []
            for wi in draw:
                tp = work / "tiles" / f"{wi['id']}.png"
                if not tp.exists():
                    continue
                x0, y0 = wi["x0"], wi["y0"]
                win = src[y0:y0 + n, x0:x0 + n]
                sh = float((win[..., None, :] == soil).all(-1).any(-1).mean())
                old = np.asarray(Image.open(tp).convert("RGB"))
                wat = water_mask(cls[y0:y0 + n, x0:x0 + n], m["checks"]["water_in"])
                gb = float((guard_alpha(old, bmask[y0:y0 + n, x0:x0 + n], g, wat) > 0.5).mean()) if bmask is not None else 0.0
                if sh >= ra["soil_min"] or gb >= ra["guard_min"]:
                    ids.append(wi["id"])
                    print(f"  redraw {wi['id']}: soil {sh:.3f}, invented buildings {gb:.3f}", flush=True)
        else:
            ids = [t for t in args.redraw.split(",") if t]
            bad = [t for t in ids if t not in {wi["id"] for wi in draw}]
            if bad:
                print(f"--redraw: not drawn windows of {args.district}: {bad}")
                return 1
        for t in ids:
            (work / "tiles" / f"{t}.png").unlink(missing_ok=True)
            for f in (work / "cond").glob(f"{t}*.pt"):
                if f.stem in (t, f"{t}_dry", f"{t}_forest"):
                    f.unlink()
        print(f"redraw: {len(ids)} windows {ids}", flush=True)
    fsuf = "_forest" if m.get("forest_prompt") == "prompt_forest" else f"_{m.get('forest_prompt')}"   # own conditioning per prompt
    if args.redo:  # #24: named windows -> deleted tile, forest-prompt tries (other seeds than the kept try)
        ids = [t for t in args.redo.split(",") if t]
        bad = [t for t in ids if t not in {wi["id"] for wi in draw}]
        if bad:
            print(f"--redo: not drawn windows of {args.district}: {bad}")
            return 1
        for t in ids:
            (work / "tiles" / f"{t}.png").unlink(missing_ok=True)
        args.redo_set = set(getattr(args, "redo_set", set())) | set(ids)
        print(f"redo: {ids}", flush=True)
    if getattr(args, "late", False):
        for t in set(getattr(args, "redo_set", set())) | {t for t in args.redraw.split(",") if t and args.redraw != "auto"}:
            meta["tiles"].setdefault(t, {})["late"] = True
    late = {t for t, v in meta["tiles"].items() if v.get("late")}
    if late:   # #24 round 4: drawn + pasted after every other window (all neighbours known), wide feather
        draw = [wi for wi in draw if wi["id"] not in late] + [wi for wi in draw if wi["id"] in late]
        print(f"late windows (full context, blend {m['late_blend_px']} px): {sorted(late)}", flush=True)
    t_all = time.time()
    if not cfg.get("_modal"):
        install_node(cfg)
    if not cfg.get("_modal") and comfy_alive(cfg):
        print(f"a ComfyUI already answers on {comfy_url(cfg)}: stop it first (this script needs its own flags)")
        return 1

    # session A: text encoder only -> conditioning per window (reference moved by pre_shift_px)
    sx, sy = m["pre_shift_px"]
    wmask = water_mask(cls, m["checks"]["water_in"])
    gmin = m["checks"].get("green_in_min", 1.0)
    for wi in wins:
        wi["water"] = round(float(wmask[wi["y0"]:wi["y0"] + n, wi["x0"]:wi["x0"] + n].mean()), 4)
        wi["prompt"] = "prompt_dry" if wi["water"] < m["dry_water_max"] else m["prompt"]
        win = src[wi["y0"]:wi["y0"] + n, wi["x0"]:wi["x0"] + n]
        wi["green"] = round(float(green_px(np.asarray(win), m["checks"]).mean()), 3)  # same rule as check()
        wi["forest"] = bool(m.get("forest_prompt")) and (wi["green"] >= gmin or wi["id"] in getattr(args, "redo_set", ()))
    cdir = PurePosixPath("/tmp/cond") if cfg.get("_modal") else work / "cond"  # Modal: .pt stay in the container
    todo = [wi for wi in draw if not (work / "tiles" / f"{wi['id']}.png").exists()]  # #20: finished windows need no encode
    if not cfg.get("_modal"):
        todo = [wi for wi in todo if not (work / "cond" / f"{wi['id']}_dry.pt").exists()
                or (wi["forest"] and not (work / "cond" / f"{wi['id']}{fsuf}.pt").exists())]
    if todo:
        s = sA = Session(cfg, work / "logs" / "comfy_A.log")
        t0 = time.time()
        times = []
        try:
            for wi in todo:
                ref = crop(src, wi["x0"] - sx, wi["y0"] - sy, n)
                t = time.time()
                rp = save_png(ref, work / "in" / f"{wi['id']}_ref.png")
                keys = [(wi["prompt"], cdir / f"{wi['id']}.pt"), ("prompt_dry", cdir / f"{wi['id']}_dry.pt")]
                if wi["forest"]:
                    keys.append((m["forest_prompt"], cdir / f"{wi['id']}{fsuf}.pt"))
                for key, pt in keys:
                    if not cfg.get("_modal") and Path(pt).exists():
                        continue
                    s.run(lambda: encode_graph(cfg, up(cfg, rp), pt, key))
                times.append(round(time.time() - t, 1))
                print(f"encode {wi['id']}: {times[-1]} s", flush=True)
        finally:
            if m["one_session"]:
                s.free()
            else:
                s.close()
        meta["encode"] = {"n": len(todo), "seconds": round(time.time() - t0, 1), "per_job_s": times,
                          "comfy_start_s": s.starts, "crashes": s.crashes}

    # session B: diffusion model only, checkerboard rounds
    if m["one_session"] and todo:
        s = sA  # same ComfyUI: encode all -> /free -> diffuse all
    else:
        s = Session(cfg, work / "logs" / "comfy_B.log")
    jobs: list[float] = []
    t0 = time.time()
    try:
        for wi in draw:
            tid = wi["id"]
            tp = work / "tiles" / f"{tid}.png"
            x0, y0 = wi["x0"], wi["y0"]
            inp = src[y0:y0 + n, x0:x0 + n]
            k = known[y0:y0 + n, x0:x0 + n]
            bl = m["late_blend_px"] if tid in late else blend
            regen = ~(box(k, bl) >= 0.999) if k.any() else np.ones((n, n), bool)
            bwin = bmask[y0:y0 + n, x0:x0 + n] if bmask is not None else None
            if not tp.exists():
                ctx = np.where(k[..., None], canvas[y0:y0 + n, x0:x0 + n], inp)
                cp = save_png(ctx, work / "in" / f"{tid}_canvas.png")
                mp = save_png((regen * 255).astype(np.uint8), work / "in" / f"{tid}_mask.png")
                cond = cdir / f"{tid}.pt"
                tries = []
                best = None
                dn = getattr(args, "denoise", 1.0)
                plan = [(so, cond) for so in dcfg.get("ai_attempts", m["attempts"])]  # #24: district may take fewer tries (local GPU time)
                if tid in getattr(args, "redo_set", ()):  # the normal tries (same seeds) already failed the green check
                    plan, wi["forest"] = [], True
                if wi["forest"]:  # #24: after the normal tries, forest-prompt tries (only while the green check fails)
                    plan += [(so, cdir / f"{tid}{fsuf}.pt") for so in dcfg.get("forest_attempts", m.get("forest_attempts", []))]
                nn = len(plan) - len(dcfg.get("forest_attempts", m.get("forest_attempts", []))) if wi["forest"] else len(plan)  # normal tries
                for ai, (so, cnd) in enumerate(plan):
                    if ai >= nn and best is not None and best[1]["green_ok"]:
                        break  # forest tries only fix the green loss
                    seed = cfg["seed"] + wi["index"] * 100 + so
                    t = time.time()
                    out = fetch(cfg, s.run(lambda: sample_graph(cfg, cnd, up(cfg, cp), up(cfg, mp), seed, dn)))
                    jobs.append(round(time.time() - t, 1))
                    Image.fromarray(out).save(work / "raw" / f"{tid}_a{ai}.png")
                    dx, dy = shift_px(Image.fromarray(inp), Image.fromarray(out))
                    if wi["round"] == 0 and 2 <= max(abs(dx), abs(dy)) <= m["align_max_px"]:
                        out = crop(out, int(dx), int(dy), n)  # move content back by (dx, dy)
                    c = check(inp, out, cls[y0:y0 + n, x0:x0 + n], regen, cfg, bwin)
                    tries.append({"attempt": ai, "seed": seed, "denoise": dn, "seconds": jobs[-1],
                                  "prompt": "forest" if ai >= nn else wi["prompt"],
                                  "shift": [dx, dy], **{k2: v for k2, v in c.items() if not k2.startswith("_")}})
                    print(f"{tid} r{wi['round']} a{ai}: {jobs[-1]} s, {tries[-1]}", flush=True)
                    if best is None or c["score"] < best[1]["score"]:
                        best = (out, c, ai)
                    if c["ok"]:
                        break
                    if ai == nn - 1 and best[1]["green_ok"]:
                        break  # failed for other reasons: no forest tries
                out, c, ai = best
                if not c["ok"] and c["_invented"].any():  # redraw only the made-up water, no-water prompt
                    fm = (box(c["_invented"], m["fix_grow_px"]) > 0) & regen
                    fp = save_png(out, work / "in" / f"{tid}_fix.png")
                    fmp = save_png((fm * 255).astype(np.uint8), work / "in" / f"{tid}_fixmask.png")
                    seed = cfg["seed"] + wi["index"] * 100 + m["fix_seed"]
                    t = time.time()
                    out2 = fetch(cfg, s.run(lambda: sample_graph(cfg, cdir / f"{tid}_dry.pt", up(cfg, fp),
                                                                 up(cfg, fmp), seed, 1.0)))
                    jobs.append(round(time.time() - t, 1))
                    Image.fromarray(out2).save(work / "raw" / f"{tid}_fix.png")
                    c2 = check(inp, out2, cls[y0:y0 + n, x0:x0 + n], regen, cfg, bwin)
                    tries.append({"attempt": "fix", "seed": seed, "seconds": jobs[-1],
                                  **{k2: v for k2, v in c2.items() if not k2.startswith("_")}})
                    print(f"{tid} fix: {tries[-1]}", flush=True)
                    if c2["score"] < c["score"]:
                        out, c, ai = out2, c2, "fix"
                out, info = fix_water(inp, out, cls[y0:y0 + n, x0:x0 + n], regen, c["_invented"], cfg,
                                      replace_invented=not c["ok"])
                Image.fromarray(out).save(tp)
                meta["tiles"][tid] = {**{k2: wi[k2] for k2 in ("x0", "y0", "round", "index", "water", "prompt")}, "chosen": ai,
                                      "tries": tries, "fix": info, **({"late": True} if tid in late else {})}
                meta_p.write_text(json.dumps(meta, indent=1), "utf-8")
            paste(canvas, known, wi, np.asarray(Image.open(tp).convert("RGB")), regen, bl)

        # "before": rounds 2-4 windows drawn alone (no context), for the seam numbers + naive mosaic
        if dcfg.get("measure_seams", m["measure_seams"]):  # #20: district may switch it off (GPU cost)
            for wi in draw:
                ip = work / "indep" / f"{wi['id']}.png"
                if wi["round"] == 0 or ip.exists():
                    continue
                x0, y0 = wi["x0"], wi["y0"]
                inp = src[y0:y0 + n, x0:x0 + n]
                cp = save_png(inp, work / "in" / f"{wi['id']}_alone.png")
                mp = save_png(np.full((n, n), 255, np.uint8), work / "in" / "full_mask.png")
                seed = cfg["seed"] + wi["index"] * 100
                t = time.time()
                out = fetch(cfg, s.run(lambda: sample_graph(cfg, cdir / f"{wi['id']}.pt", up(cfg, cp),
                                                            up(cfg, mp), seed, 1.0)))
                jobs.append(round(time.time() - t, 1))
                print(f"alone {wi['id']}: {jobs[-1]} s", flush=True)
                Image.fromarray(out).save(ip)
    finally:
        s.close()
    if jobs:
        meta["sample"] = {"jobs": len(jobs), "seconds": round(time.time() - t0, 1), "per_job_s": jobs,
                          "median_job_s": float(np.median(jobs)), "comfy_start_s": s.starts, "crashes": s.crashes}
        meta["run_seconds"] = round(time.time() - t_all, 1)

    # seams: overlap mean diff /255 between neighbouring windows, alone vs with context
    final = {wi["id"]: np.asarray(Image.open(work / "tiles" / f"{wi['id']}.png").convert("RGB")) for wi in draw}
    final |= {wi["id"]: canvas[wi["y0"]:wi["y0"] + n, wi["x0"]:wi["x0"] + n] for wi in wins if wi.get("base")}
    alone = {wi["id"]: np.asarray(Image.open(work / ("raw" if wi["round"] == 0 else "indep") /
                                             (f"{wi['id']}_a0.png" if wi["round"] == 0 else f"{wi['id']}.png"))
                                  .convert("RGB")) for wi in draw
             if (work / "indep" / f"{wi['id']}.png").exists() or wi["round"] == 0}
    bid = {wi["id"] for wi in wins if wi.get("base")}  # base-base pairs are the base's own seams: not counted
    pairs = [(a, b, d) for a, b, d in overlap_pairs(wins, final) if not (a in bid and b in bid)]
    before, after = overlap_diffs(draw, alone), [d for _, _, d in pairs]
    meta["seams"] = {"before_alone": before, "after_checkerboard": after,
                     "before_mean": round(float(np.mean(before)), 2) if before else None,
                     "after_mean": round(float(np.mean(after)), 2) if after else None}
    if base:  # seams of new windows against the base district's windows only
        vs = [d for a, b, d in pairs if (a in bid) != (b in bid)]
        meta["seams"]["vs_base"] = vs
        meta["seams"]["vs_base_mean"] = round(float(np.mean(vs)), 2) if vs else None
    meta["windows"] = wins
    meta["origin_px"] = json.loads((mos / f"{args.district}_{m['source_style']}.json").read_text("utf-8"))["origin_px"]
    meta["size_px"] = [w, h]  # #24: the frame the windows are in (05e may re-cut the mosaics later)
    meta_p.write_text(json.dumps(meta, indent=1), "utf-8")
    if len(alone) == len(wins) and not base:
        Image.fromarray(naive_blend(wins, alone, h, w, m["min_overlap_px"] // 2)).save(work / "naive.png")

    canvas = osm_water(canvas, cls, src, cfg)
    if cover:  # #24: the AI invents whole streets on the black px of edge windows -> black again outside the cover
        cm = np.zeros((h, w), bool)
        for a, b_, c, d in cover:
            cm[b_:d, a:c] = True
        canvas = np.where(cm[..., None], canvas, 0).astype(np.uint8)
        del cm
    tif = mos / f"{args.district}_{ost}.tif"
    t = cfg["stitch"]["tiff"]
    img = pyvips.Image.new_from_memory(canvas.tobytes(), w, h, 3, "uchar").copy(interpretation="srgb")
    tmp = tif.with_suffix(".tmp.tif")
    img.tiffsave(str(tmp), compression=t["compression"], tile=True, tile_width=t["tile_px"],
                 tile_height=t["tile_px"], bigtiff=True)
    tmp.replace(tif)
    src_meta = json.loads((mos / f"{args.district}_{m['source_style']}.json").read_text("utf-8"))
    (mos / f"{args.district}_{ost}.json").write_text(json.dumps(
        {"style": ost, "source": m["source_style"], "squares": src_meta["squares"],
         "origin_px": src_meta["origin_px"], "size_px": [w, h], "windows": len(wins), "seams": meta["seams"]},
        indent=1), "utf-8")
    print(f"{tif.name}: {w}x{h}, seams before {meta['seams']['before_mean']} -> after {meta['seams']['after_mean']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
