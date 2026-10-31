"""T40 smoke test: start ComfyUI headless, check CUDA, one SDXL txt2img (+ pixel LoRA) via API.

Writes out/qa/comfy_smoke.png (+ .json with time and peak VRAM), then stops the server.
Never run while Blender renders on the GPU. --force re-runs if the PNG exists.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import threading
import time
import uuid

import requests

from common import ROOT, load_config, path
from tools import comfy_alive, comfy_url, start_comfy, stop_comfy


def workflow(cfg: dict) -> dict:
    """API-format graph: checkpoint -> LoRA -> txt2img -> fp16-fix VAE decode -> save."""
    m, s = cfg["comfy"]["models"], cfg["comfy"]["smoke"]
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": m["checkpoint"]}},
        "2": {"class_type": "LoraLoader", "inputs": {
            "model": ["1", 0], "clip": ["1", 1], "lora_name": m["lora_pixel"],
            "strength_model": 1.0, "strength_clip": 1.0}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 1], "text": s["prompt"]}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 1], "text": s["negative"]}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {
            "width": s["width"], "height": s["height"], "batch_size": 1}},
        "6": {"class_type": "KSampler", "inputs": {
            "model": ["2", 0], "positive": ["3", 0], "negative": ["4", 0], "latent_image": ["5", 0],
            "seed": cfg["seed"], "steps": s["steps"], "cfg": s["cfg"],
            "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0}},
        "7": {"class_type": "VAELoader", "inputs": {"vae_name": m["vae"]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["6", 0], "vae": ["7", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "smoke"}},
    }


def vram_used_mb() -> int:
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                         capture_output=True, text=True, check=True)
    return int(out.stdout.split()[0])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    cfg = load_config()
    qa = path(cfg, "qa")
    out_png = qa / "comfy_smoke.png"
    if out_png.exists() and not args.force:
        print(f"skip: {out_png} exists (--force to redo)")
        return
    qa.mkdir(parents=True, exist_ok=True)

    proc = start_comfy(cfg, log=qa / "comfy_smoke.log")
    try:
        stats = comfy_alive(cfg) or {}
        devs = stats.get("devices", [])
        print("devices:", [(d["name"], d["type"], round(d["vram_total"] / 2**30, 1)) for d in devs])
        if not any(d["type"] == "cuda" for d in devs):
            raise SystemExit("no CUDA device in /system_stats")

        url = comfy_url(cfg)
        peak = [vram_used_mb()]
        done = threading.Event()

        def watch() -> None:
            while not done.is_set():
                peak[0] = max(peak[0], vram_used_mb())
                time.sleep(0.5)

        threading.Thread(target=watch, daemon=True).start()
        t0 = time.time()
        r = requests.post(url + "/prompt", json={"prompt": workflow(cfg), "client_id": uuid.uuid4().hex})
        r.raise_for_status()
        pid = r.json()["prompt_id"]
        deadline = t0 + cfg["comfy"]["job_timeout_s"]
        hist: dict = {}
        while time.time() < deadline:
            hist = requests.get(f"{url}/history/{pid}").json().get(pid, {})
            if hist.get("status", {}).get("completed") or hist.get("status", {}).get("status_str") == "error":
                break
            time.sleep(1)
        secs = time.time() - t0
        done.set()
        if not hist.get("status", {}).get("completed"):
            raise SystemExit(f"job failed: {json.dumps(hist.get('status'), indent=1)[:2000]}")
        img = hist["outputs"]["9"]["images"][0]
        png = requests.get(url + "/view", params=img).content
        out_png.write_bytes(png)
        info = {"seconds": round(secs, 1), "peak_vram_mb": peak[0], "device": devs[0]["name"],
                "comfyui": stats.get("system", {}).get("comfyui_version"),
                "pytorch": stats.get("system", {}).get("pytorch_version"),
                "workflow": workflow(cfg)}
        out_png.with_suffix(".json").write_text(json.dumps(info, indent=1), encoding="utf-8")
        print(f"ok: {out_png.relative_to(ROOT)} in {secs:.1f} s, peak VRAM {peak[0]} MB")
    finally:
        stop_comfy(proc)


if __name__ == "__main__":
    main()
