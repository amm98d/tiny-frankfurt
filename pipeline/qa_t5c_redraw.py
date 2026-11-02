"""T5C: local AI redraw test. Qwen-Image-Edit-2509 (GGUF) redraws pilot mosaic crops into an
illustrated isometric map look, optionally with a style reference image (multi-image input).

Reads out/mosaic/pilot_<style>.tif + config `ai_redraw`; writes out/qa/t5C/<crop>__<variant>.png,
out/qa/t5C/results.json, out/qa/t5C_ai_redraw.html, out/qa/t5C_preview.png.
Skips finished outputs unless --force. --report = only rebuild page + preview (no ComfyUI).
"""
from __future__ import annotations

import argparse
import html
import io
import json
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import numpy as np
import requests
from PIL import Image, ImageDraw

from common import ROOT, load_config, path
from tools import comfy_url, start_comfy, stop_comfy

Image.MAX_IMAGE_PIXELS = None


def vram_used_mb() -> int:
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                         capture_output=True, text=True, check=True)
    return int(out.stdout.split()[0])


def make_crops(cfg: dict[str, Any], d: Path) -> dict[str, Path]:
    a = cfg["ai_redraw"]
    n = a["crop_px"]
    out: dict[str, Path] = {}
    mosaics: dict[str, Image.Image] = {}
    for name, (style, x0, y0) in a["crops"].items():
        p = d / f"{name}__input.png"
        if not p.exists():
            if style not in mosaics:
                mosaics[style] = Image.open(path(cfg, "mosaic") / f"pilot_{style}.tif").convert("RGB")
            mosaics[style].crop((x0, y0, x0 + n, y0 + n)).save(p)
        out[name] = p
    return out


def upload(url: str, p: Path) -> str:
    r = requests.post(url + "/upload/image", files={"image": (p.name, p.read_bytes(), "image/png")},
                      data={"type": "temp", "overwrite": "true"})
    r.raise_for_status()
    return f"{r.json()['name']} [temp]"


def build_graph(cfg: dict[str, Any], img: str, ref: str | None, denoise: float, prompt: str) -> dict[str, Any]:
    a = cfg["ai_redraw"]
    g = json.loads((ROOT / a["workflow"]).read_text("utf-8"))
    g["unet"]["inputs"]["unet_name"] = a["unet"]
    g["clip"]["inputs"]["clip_name"] = a["clip"]
    g["vae"]["inputs"]["vae_name"] = a["vae"]
    g["lora"]["inputs"]["lora_name"] = a["lora"]
    g["shift"]["inputs"]["shift"] = a["shift"]
    g["img"]["inputs"]["image"] = img
    g["pos"]["inputs"]["prompt"] = a[prompt]
    if ref:
        g["ref"]["inputs"]["image"] = ref
    else:
        del g["ref"], g["pos"]["inputs"]["image2"], g["neg"]["inputs"]["image2"]
    g["sample"]["inputs"].update(seed=cfg["seed"], steps=a["steps"], denoise=denoise)
    return g


def run_job(cfg: dict[str, Any], graph: dict[str, Any]) -> Image.Image:
    url = comfy_url(cfg)
    r = requests.post(url + "/prompt", json={"prompt": graph, "client_id": uuid.uuid4().hex})
    if r.status_code != 200:
        raise SystemExit(f"/prompt rejected: {r.text[:2000]}")
    pid = r.json()["prompt_id"]
    deadline = time.time() + cfg["comfy"]["job_timeout_s"] * 2
    while time.time() < deadline:
        hist = requests.get(f"{url}/history/{pid}").json().get(pid, {})
        st = hist.get("status", {})
        if st.get("completed"):
            img = hist["outputs"]["out"]["images"][0]
            return Image.open(io.BytesIO(requests.get(url + "/view", params=img).content)).convert("RGB")
        if st.get("status_str") == "error":
            raise SystemExit(f"job failed: {json.dumps(st, indent=1)[:3000]}")
        time.sleep(0.5)
    raise TimeoutError("ComfyUI job timed out")


# --- faithfulness ----------------------------------------------------------------------------


def edges(im: Image.Image, top: float) -> np.ndarray:
    g = np.asarray(im.convert("L"), np.float32)
    p = np.pad(g, 1, mode="edge")
    gx = (p[1:-1, 2:] - p[1:-1, :-2]) * 2 + p[:-2, 2:] - p[:-2, :-2] + p[2:, 2:] - p[2:, :-2]
    gy = (p[2:, 1:-1] - p[:-2, 1:-1]) * 2 + p[2:, :-2] - p[:-2, :-2] + p[2:, 2:] - p[:-2, 2:]
    m = np.hypot(gx, gy)
    return m >= np.quantile(m, 1 - top)


def dilate(m: np.ndarray, r: int) -> np.ndarray:
    o = m.copy()
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            o |= np.roll(np.roll(m, dy, 0), dx, 1)
    return o


def shift_px(a: Image.Image, b: Image.Image) -> tuple[float, float]:
    """Global (dx, dy) of b vs a by phase correlation."""
    x = np.asarray(a.convert("L"), np.float32)
    y = np.asarray(b.convert("L"), np.float32)
    x, y = x - x.mean(), y - y.mean()
    f = np.fft.fft2(x).conj() * np.fft.fft2(y)
    c = np.fft.ifft2(f / (np.abs(f) + 1e-6)).real
    iy, ix = np.unravel_index(np.argmax(c), c.shape)
    h, w = c.shape
    return float(ix if ix < w // 2 else ix - w), float(iy if iy < h // 2 else iy - h)


def faithfulness(inp: Image.Image, out: Image.Image, cfg: dict[str, Any]) -> dict[str, float]:
    a = cfg["ai_redraw"]
    out = out.resize(inp.size, Image.LANCZOS) if out.size != inp.size else out
    ei, eo = edges(inp, a["edge_top_frac"]), edges(out, a["edge_top_frac"])
    r = a["edge_tol_px"]
    rec = float((ei & dilate(eo, r)).sum() / max(ei.sum(), 1))
    pre = float((eo & dilate(ei, r)).sum() / max(eo.sum(), 1))
    # chance level: same edges vs a 24 px shifted copy of the input (unrelated alignment)
    sh = np.roll(np.roll(ei, 24, 0), 24, 1)
    chance = float((ei & dilate(sh, r)).sum() / max(ei.sum(), 1))
    dx, dy = shift_px(inp, out)
    return {"edge_recall": round(rec, 3), "edge_precision": round(pre, 3), "chance": round(chance, 3),
            "shift_dx": dx, "shift_dy": dy}


def overlay(inp: Image.Image, out: Image.Image, cfg: dict[str, Any]) -> Image.Image:
    """Output greyed, input edges red, output edges cyan, both = white."""
    a = cfg["ai_redraw"]
    out = out.resize(inp.size, Image.LANCZOS) if out.size != inp.size else out
    ei, eo = edges(inp, a["edge_top_frac"]), edges(out, a["edge_top_frac"])
    base = (np.asarray(out.convert("L"), np.float32)[..., None] * 0.35).repeat(3, 2)
    base[ei & ~eo] = (255, 40, 40)
    base[eo & ~ei] = (40, 220, 255)
    base[ei & eo] = (255, 255, 255)
    return Image.fromarray(base.astype(np.uint8))


# --- report ----------------------------------------------------------------------------------


def report(cfg: dict[str, Any], d: Path, res: dict[str, Any]) -> None:
    a = cfg["ai_redraw"]
    qa = path(cfg, "qa")
    best = res.get("best", {})
    rows = []
    for crop in a["crops"]:
        cells = [f'<figure><a href="t5C/{crop}__input.png"><img src="t5C/{crop}__input.png"></a>'
                 f'<figcaption>input ({a["crops"][crop][0]})</figcaption></figure>']
        for v in a["variants"]:
            p = d / f"{crop}__{v}.png"
            if not p.exists():
                continue
            m = res["runs"].get(f"{crop}__{v}", {})
            cap = f'{v} - {m.get("seconds", "?")} s, edges {m.get("edge_recall", "?")}'
            cells.append(f'<figure><a href="t5C/{p.name}"><img src="t5C/{p.name}"></a><figcaption>{html.escape(cap)}'
                         f' · <a href="t5C/{crop}__{v}__edges.png">edges</a></figcaption></figure>')
        rows.append(f"<h2>{crop}</h2><div class=row>{''.join(cells)}</div>")
    s = res.get("summary", {})
    page = f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>T5C AI redraw</title><style>body{{font:14px sans-serif;margin:8px;background:#222;color:#eee}}
.row{{display:flex;gap:6px;overflow-x:auto}}figure{{margin:0;flex:0 0 46%;max-width:420px}}
img{{width:100%;display:block}}figcaption{{font-size:12px;color:#bbb}}a{{color:#8cf}}</style>
<h1>T5C: Qwen-Image-Edit-2509 redraw (local)</h1>
<p>{html.escape(json.dumps(s))}</p><p>Swipe sideways per row. Tap = full size. "edges" = red input edges,
cyan output edges, white = both.</p>{''.join(rows)}"""
    (qa / "t5C_ai_redraw.html").write_text(page, "utf-8")

    tiles = []
    for crop in a["crops"]:
        v = best.get(crop)
        if not v or not (d / f"{crop}__{v}.png").exists():
            continue
        i = Image.open(d / f"{crop}__input.png").resize((640, 640), Image.LANCZOS)
        o = Image.open(d / f"{crop}__{v}.png").resize((640, 640), Image.LANCZOS)
        t = Image.new("RGB", (1290, 666), (34, 34, 34))
        t.paste(i, (0, 26)), t.paste(o, (650, 26))
        ImageDraw.Draw(t).text((4, 6), f"{crop}: input  |  {v}", fill=(240, 240, 240))
        tiles.append(t)
    if tiles:
        sheet = Image.new("RGB", (1290, 666 * len(tiles)))
        for k, t in enumerate(tiles):
            sheet.paste(t, (0, 666 * k))
        sheet.save(qa / "t5C_preview.png")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--report", action="store_true", help="only rebuild page + preview")
    ap.add_argument("--crops", default="", help="comma list (default: all)")
    ap.add_argument("--variants", default="", help="comma list (default: all)")
    args = ap.parse_args()
    cfg = load_config()
    a = cfg["ai_redraw"]
    d = path(cfg, "qa") / "t5C"
    d.mkdir(parents=True, exist_ok=True)
    rp = d / "results.json"
    res: dict[str, Any] = json.loads(rp.read_text("utf-8")) if rp.exists() else {"runs": {}}
    crops = make_crops(cfg, d)
    if args.report:
        report(cfg, d, res)
        return 0

    want_c = [c for c in crops if not args.crops or c in args.crops.split(",")]
    want_v = [v for v in a["variants"] if not args.variants or v in args.variants.split(",")]
    jobs = [(c, v) for v in want_v for c in want_c if args.force or not (d / f"{c}__{v}.png").exists()]
    if not jobs:
        print("nothing to do (--force to redo)")
        report(cfg, d, res)
        return 0

    # one fresh ComfyUI per job: with 16 GB RAM the 2nd job crashed (access violation in the GGUF
    # text-encoder reload), so every job pays the model load (that is the honest per-tile time here)
    peak = [0]
    stop = threading.Event()

    def watch() -> None:
        while not stop.is_set():
            peak[0] = max(peak[0], vram_used_mb())
            time.sleep(0.5)

    threading.Thread(target=watch, daemon=True).start()
    for c, v in jobs:
        proc = start_comfy(cfg, log=d / "comfy.log", extra=a["comfy_args"])
        try:
            url = comfy_url(cfg)
            ref, dn, pk = a["variants"][v]
            ref_name = upload(url, Path(a["refs"][ref])) if ref else None
            peak[0] = 0
            t0 = time.time()
            out = run_job(cfg, build_graph(cfg, upload(url, crops[c]), ref_name, dn, pk))
            sec = round(time.time() - t0, 1)
        finally:
            stop_comfy(proc)
        log = (d / "comfy.log").read_text("utf-8", errors="replace")
        its = [float(x) for x in re.findall(r"([0-9.]+)s/it\]", log)]
        out.save(d / f"{c}__{v}.png")
        inp = Image.open(crops[c]).convert("RGB")
        overlay(inp, out, cfg).save(d / f"{c}__{v}__edges.png")
        m = {"seconds": sec, "sampling_s_per_step": its[-1] if its else None, "peak_vram_mb": peak[0],
             "out_size": list(out.size), **faithfulness(inp, out, cfg)}
        res["runs"][f"{c}__{v}"] = m
        rp.write_text(json.dumps(res, indent=1), "utf-8")
        print(c, v, m, flush=True)
    stop.set()
    report(cfg, d, res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
