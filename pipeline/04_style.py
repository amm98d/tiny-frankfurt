"""AI redraw of rendered squares: ComfyUI SDXL img2img + ControlNet over HTTP (T41, DECISIONS T9/T10).

Reads out/render/<id>.png (shader look, style.active) + <id>.exr (passes) + <id>.json (frame).
Writes out/styled/<id>.png + <id>.json (all params, timing, VRAM).
The square is redrawn in overlapping tiles (config ai_style.tile_px / overlap_px) laid on the GLOBAL
image grid (frame px_window), so neighbouring squares cut identical tiles where they overlap; tiles
are feather-blended inside the square. Seed per tile = hash(config seed, tile global x/y).
Control images: height above ground (from the EXR depth pass, fixed global scale) + geometry lines.
Starts ComfyUI if it is not running and stops it at the end. Never run while Blender renders.
--qa: only the tiles under config qa.style_crops -> out/qa/ai_crops.png (shader vs AI), for tuning.
"""
from __future__ import annotations

import hashlib
import io
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import numpy as np
import requests
from PIL import Image

from common import ROOT, base_args, load_config, path, resolve_squares, view_axes
from qa_comfy_smoke import vram_used_mb
from shader_style import load_passes, outline_mask
from tools import comfy_alive, comfy_url, start_comfy, stop_comfy

Tile = tuple[int, int, int, int]  # x, y, w, h in the square's render (px)


# --- control images -------------------------------------------------------------------------


def height_map(depth: np.ndarray, frame: dict[str, Any], cfg: dict[str, Any]) -> np.ndarray:
    """Height (m) above the z=0 ground of the surface seen in each pixel. Same value in every square.

    Ortho camera: ground depth is linear in the image row; (ground depth - depth) * sin(pitch) = height.
    """
    _, up, back = view_axes(cfg)
    h_px = depth.shape[0]
    v = (h_px / 2 - (np.arange(h_px, dtype=np.float32)[:, None] + 0.5)) * frame["m_per_px"]
    ground = (frame["camera_location"][2] + v * up[2]) / back[2]
    return (ground - depth) * back[2]


def control_images(exr: Path, frame: dict[str, Any], cfg: dict[str, Any]) -> dict[str, np.ndarray]:
    """uint8 (H,W) depth-like (tall = bright, fixed global scale) and line images (white on black)."""
    a = cfg["ai_style"]
    p = load_passes(exr)
    d = a["control"]["depth"]
    h = np.clip(height_map(p["depth"], frame, cfg) / d["height_max_m"], 0, 1) ** d["gamma"]
    depth = (d["floor"] + (1 - d["floor"]) * h) * 255
    lines = outline_mask(p, cfg["style"]["variants"][cfg["style"]["active"]]["outline"])
    return {"depth": (depth + 0.5).astype(np.uint8), "line": lines.astype(np.uint8) * 255}


# --- tiles on the global grid ---------------------------------------------------------------


def axis_starts(g0: int, n: int, tile: int, stride: int) -> list[int]:
    """Tile starts (local px) along one axis: global multiples of stride, edge tiles shifted inside."""
    if n <= tile:
        return [0]
    k0, k1 = (g0 - tile) // stride + 1, (g0 + n - 1) // stride  # every global tile touching [g0, g0+n)
    starts = sorted({min(max(k * stride - g0, 0), n - tile) for k in range(k0, k1 + 1)})
    # edge tile (clipped inside) almost on top of its global neighbour: drop the neighbour
    if len(starts) > 2 and starts[1] - starts[0] < stride // 4:
        starts.pop(1)
    if len(starts) > 2 and starts[-1] - starts[-2] < stride // 4:
        starts.pop(-2)
    return starts


def tile_grid(frame: dict[str, Any], a: dict[str, Any]) -> list[Tile]:
    x0, y0, w, h = frame["px_window"]
    t, s = a["tile_px"], a["tile_px"] - a["overlap_px"]
    return [(x, y, t, t) for y in axis_starts(y0, h, t, s) for x in axis_starts(x0, w, t, s)]


def zoom(arr: np.ndarray, f: int) -> np.ndarray:
    """Nearest-neighbour upscale (keeps hard pixel edges) so SD works at gen_scale x the render size."""
    return arr if f == 1 else arr.repeat(f, 0).repeat(f, 1)


def tile_seed(seed: int, gx: int, gy: int) -> int:
    return int.from_bytes(hashlib.sha256(f"{seed}:{gx}:{gy}".encode()).digest()[:4], "little")


def feather(tile: Tile, shape: tuple[int, int], ramp: int) -> np.ndarray:
    """Blend weight: linear ramp over `ramp` px at tile edges that lie inside the square."""
    x, y, w, h = tile

    def ax(n: int, lo_edge: bool, hi_edge: bool) -> np.ndarray:
        i = np.arange(n, dtype=np.float32) + 0.5
        r = np.ones(n, np.float32)
        if not lo_edge:
            r = np.minimum(r, i / ramp)
        if not hi_edge:
            r = np.minimum(r, (n - i) / ramp)
        return r

    wy = ax(h, y == 0, y + h == shape[0])
    wx = ax(w, x == 0, x + w == shape[1])
    return wy[:, None] * wx[None, :]


# --- ComfyUI --------------------------------------------------------------------------------


def upload(url: str, name: str, arr: np.ndarray) -> str:
    """Upload to ComfyUI's temp folder (wiped on server start/stop); returns the LoadImage name."""
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, "PNG")
    r = requests.post(url + "/upload/image", files={"image": (name, buf.getvalue(), "image/png")},
                      data={"type": "temp", "overwrite": "true"})
    r.raise_for_status()
    return f"{r.json()['name']} [temp]"


def build_graph(cfg: dict[str, Any], images: dict[str, str], seed: int) -> dict[str, Any]:
    a, m = cfg["ai_style"], cfg["comfy"]["models"]
    g = json.loads((ROOT / a["workflow"]).read_text("utf-8"))
    g["ckpt"]["inputs"]["ckpt_name"] = m["checkpoint"]
    g["vae"]["inputs"]["vae_name"] = m["vae"]
    g["cn"]["inputs"]["control_net_name"] = m["controlnet"]
    g["lora"]["inputs"].update(lora_name=m["lora_pixel"], strength_model=a["lora_strength"], strength_clip=a["lora_strength"])
    g["pos"]["inputs"]["text"] = a["prompt"]
    g["neg"]["inputs"]["text"] = a["negative"]
    g["init"]["inputs"]["image"] = images["init"]
    for k in ("depth", "line"):
        c = a["control"][k]
        g[f"{k}_img"]["inputs"]["image"] = images[k]
        g[f"{k}_apply"]["inputs"].update(strength=c["strength"], start_percent=c["start"], end_percent=c["end"])
    g["sample"]["inputs"].update(seed=seed, steps=a["steps"], cfg=a["cfg"], sampler_name=a["sampler"],
                                 scheduler=a["scheduler"], denoise=a["denoise"])
    return g


def run_job(cfg: dict[str, Any], graph: dict[str, Any]) -> np.ndarray:
    url = comfy_url(cfg)
    r = requests.post(url + "/prompt", json={"prompt": graph, "client_id": uuid.uuid4().hex})
    if r.status_code != 200:
        raise SystemExit(f"/prompt rejected: {r.text[:2000]}")
    pid = r.json()["prompt_id"]
    deadline = time.time() + cfg["comfy"]["job_timeout_s"]
    while time.time() < deadline:
        hist = requests.get(f"{url}/history/{pid}").json().get(pid, {})
        st = hist.get("status", {})
        if st.get("completed"):
            img = hist["outputs"]["out"]["images"][0]
            png = requests.get(url + "/view", params=img).content
            return np.asarray(Image.open(io.BytesIO(png)).convert("RGB"))
        if st.get("status_str") == "error":
            raise SystemExit(f"job failed: {json.dumps(st, indent=1)[:2000]}")
        time.sleep(0.5)
    raise TimeoutError("ComfyUI job timed out")


# --- per square -----------------------------------------------------------------------------


def qa_tiles(tiles: list[Tile], cfg: dict[str, Any]) -> list[Tile]:
    def hit(t: Tile, c: list[int]) -> bool:
        return t[0] < c[0] + c[2] and c[0] < t[0] + t[2] and t[1] < c[1] + c[3] and c[1] < t[1] + t[3]

    return [t for t in tiles if any(hit(t, c) for c in cfg["qa"]["style_crops"].values())]


def style_square(cfg: dict[str, Any], s: str, qa: bool) -> tuple[np.ndarray, dict[str, Any]]:
    a = cfg["ai_style"]
    rdir = path(cfg, "render")
    frame = json.loads((rdir / f"{s}.json").read_text("utf-8"))["frame"]
    src = np.asarray(Image.open(rdir / f"{s}.png").convert("RGB"))
    ctrl = control_images(rdir / f"{s}.exr", frame, cfg)
    shape = src.shape[:2]
    tiles = tile_grid(frame, a)
    if qa:
        tiles = qa_tiles(tiles, cfg)
    acc = np.zeros((*shape, 3), np.float32)
    wsum = np.zeros(shape, np.float32)
    url = comfy_url(cfg)
    gx0, gy0 = frame["px_window"][:2]
    seeds = []
    for i, (x, y, w, h) in enumerate(tiles):
        sl = np.s_[y : y + h, x : x + w]
        names = {k: upload(url, f"tf_{k}.png", zoom(img[sl], a["gen_scale"])) for k, img in
                 (("init", src), ("depth", ctrl["depth"]), ("line", ctrl["line"]))}
        seed = tile_seed(cfg["seed"], gx0 + x, gy0 + y)
        seeds.append(seed)
        t0 = time.time()
        out = run_job(cfg, build_graph(cfg, names, seed))
        if out.shape[:2] != (h, w):
            out = np.asarray(Image.fromarray(out).resize((w, h), Image.BOX))
        wt = feather((x, y, w, h), shape, a["overlap_px"])
        acc[sl] += out * wt[..., None]
        wsum[sl] += wt
        print(f"  tile {i + 1}/{len(tiles)} @ {x},{y} seed {seed}: {time.time() - t0:.1f} s")
    covered = wsum > 0
    res = src.copy()
    res[covered] = (acc[covered] / wsum[covered][:, None] + 0.5).clip(0, 255).astype(np.uint8)
    return res, {"tiles": [list(t) for t in tiles], "seeds": seeds, "frame": frame}


def qa_sheet(cfg: dict[str, Any], s: str, ai: np.ndarray, out: Path) -> None:
    """Shader (top) vs AI (bottom) at each qa.style_crops crop, zoomed."""
    src = Image.open(path(cfg, "render") / f"{s}.png").convert("RGB")
    z = cfg["qa"]["style_crop_zoom"]
    rows = [[], []]
    for x, y, w, h in cfg["qa"]["style_crops"].values():
        for row, img in zip(rows, (src, Image.fromarray(ai))):
            row.append(img.crop((x, y, x + w, y + h)).resize((w * z, h * z), Image.NEAREST))
    W = sum(c.width for c in rows[0]) + 8 * (len(rows[0]) - 1)
    H = rows[0][0].height * 2 + 8
    sheet = Image.new("RGB", (W, H), "white")
    for r, row in enumerate(rows):
        xo = 0
        for c in row:
            sheet.paste(c, (xo, r * (c.height + 8)))
            xo += c.width + 8
    sheet.save(out)


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--qa", action="store_true", help="only tiles under qa.style_crops -> out/qa/ai_crops.png")
    args = ap.parse_args()
    cfg = load_config()
    outdir = path(cfg, "styled")
    outdir.mkdir(parents=True, exist_ok=True)
    todo = [s for s in resolve_squares(cfg, args)
            if args.qa or args.force or not (outdir / f"{s}.png").exists()]
    for s in resolve_squares(cfg, args):
        if s not in todo:
            print(f"skip {s} (exists)")
    if not todo:
        return 0
    proc = start_comfy(cfg, log=path(cfg, "qa") / "comfy_04_style.log")
    try:
        peak = [vram_used_mb()]
        done = threading.Event()

        def watch() -> None:
            while not done.is_set():
                peak[0] = max(peak[0], vram_used_mb())
                time.sleep(0.5)

        threading.Thread(target=watch, daemon=True).start()
        stats = comfy_alive(cfg) or {}
        for s in todo:
            t0 = time.time()
            print(f"style {s}")
            img, meta = style_square(cfg, s, args.qa)
            secs = time.time() - t0
            if args.qa:
                out = path(cfg, "qa") / f"ai_crops_{s}.png"
                qa_sheet(cfg, s, img, out)
                print(f"qa {s}: {out.relative_to(ROOT)} in {secs:.0f} s, peak VRAM {peak[0]} MB")
                continue
            Image.fromarray(img).save(outdir / f"{s}.png")
            info = {"square": s, "seconds": round(secs, 1), "peak_vram_mb": peak[0],
                    "comfyui": stats.get("system", {}).get("comfyui_version"),
                    "seed": cfg["seed"], "ai_style": cfg["ai_style"], "models": cfg["comfy"]["models"],
                    "source": f"{cfg['paths']['render']}/{s}.png (style {cfg['style']['active']})", **meta}
            (outdir / f"{s}.json").write_text(json.dumps(info, indent=1), "utf-8")
            print(f"done {s}: {secs:.0f} s, peak VRAM {peak[0]} MB")
        done.set()
    finally:
        stop_comfy(proc)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
