"""T5E: the T5C Qwen-Image-Edit-2509 redraw on a Modal cloud GPU (ComfyUI headless, fp8 weights).

Run (ephemeral app, nothing stays deployed):
  modal run pipeline/modal_redraw.py --download-weights  # once: weights -> Modal Volume (CPU container)
  modal run pipeline/modal_redraw.py              # redraw crops on GPU -> out/qa/t5E/
  modal run pipeline/modal_redraw.py --report     # only rebuild preview (no Modal calls)
Reads out/qa/t5C/<crop>__input.png + config `ai_redraw` / `ai_redraw.modal`; writes
out/qa/t5E/<crop>__<variant>.png, out/qa/t5E/results.json, out/qa/t5E_preview.png.
Skips finished outputs unless --force.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import modal
import yaml

_LOCAL_CFG = Path(__file__).resolve().parent.parent / "config" / "project.yaml"
_REMOTE_CFG = "/cfg/project.yaml"  # str: Path would get Windows slashes
CFG: dict[str, Any] = yaml.safe_load((_LOCAL_CFG if _LOCAL_CFG.exists() else Path(_REMOTE_CFG)).read_text("utf-8"))
M: dict[str, Any] = CFG["ai_redraw"]["modal"]
MODELS = "/models"
COMFY = "/comfy"

app = modal.App(M["app"])
vol = modal.Volume.from_name(M["volume"], create_if_missing=True)

dl_image = modal.Image.debian_slim(python_version="3.11").pip_install("huggingface_hub[hf_xet]", "pyyaml")

gpu_image = (modal.Image.debian_slim(python_version="3.11")
             .apt_install("git", "libgl1", "libglib2.0-0")
             .pip_install("torch", "torchvision", "torchaudio", index_url=M["torch_index"])
             .run_commands(f"git clone --depth 1 --branch {M['comfy_ref']} https://github.com/comfyanonymous/ComfyUI {COMFY}",
                           f"pip install -r {COMFY}/requirements.txt")
             .pip_install("requests", "pyyaml"))
_NODE = _LOCAL_CFG.parent.parent / "comfy" / "custom_nodes" / "tf_cond_io.py"
if _LOCAL_CFG.exists():  # config travels with the containers (mounted at start, no rebuild)
    dl_image = dl_image.add_local_file(_LOCAL_CFG, _REMOTE_CFG)
    gpu_image = gpu_image.add_local_file(_LOCAL_CFG, _REMOTE_CFG)
serve_image = gpu_image.add_local_file(_NODE, f"{COMFY}/custom_nodes/tf_cond_io.py") if _NODE.exists() else gpu_image


@app.function(image=dl_image, volumes={MODELS: vol}, cpu=2, memory=2048, timeout=M["download_timeout_s"])
def download() -> dict[str, float]:
    """HF -> volume, skip files already there. Returns {file: seconds}."""
    import os
    import shutil

    from huggingface_hub import hf_hub_download

    took: dict[str, float] = {}
    for sub, (repo, fn) in M["weights"].items():
        dst = Path(MODELS) / sub / Path(fn).name
        if dst.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        p = hf_hub_download(repo, fn, local_dir=f"{MODELS}/_hf")
        os.replace(p, dst)
        took[dst.name] = round(time.time() - t0, 1)
        print(dst.name, took[dst.name], "s", flush=True)
    shutil.rmtree(f"{MODELS}/_hf", ignore_errors=True)
    vol.commit()
    return took


@app.function(image=gpu_image, gpu=M["gpu"], cpu=M["cpu"], memory=M["memory_mb"], volumes={MODELS: vol},
              timeout=M["gpu_timeout_s"], scaledown_window=M["scaledown_s"])
def redraw(graph: dict[str, Any], jobs: list[tuple[str, bytes]]) -> dict[str, Any]:
    """Start ComfyUI, run graph once per (name, png) in order. First job = cold (model load)."""
    import re
    import subprocess
    import uuid

    import requests

    t_entry = time.time()
    epc = Path("/tmp/extra_models.yaml")
    epc.write_text(yaml.safe_dump({"modal": {"base_path": MODELS, **{k: k for k in M["weights"]}}}))
    log = open("/tmp/comfy.log", "w")
    proc = subprocess.Popen(["python", "main.py", "--listen", "127.0.0.1", "--port", "8188",
                             "--disable-auto-launch", "--extra-model-paths-config", str(epc)],
                            cwd=COMFY, stdout=log, stderr=subprocess.STDOUT)
    url = "http://127.0.0.1:8188"
    while True:
        try:
            requests.get(url + "/system_stats", timeout=2).raise_for_status()
            break
        except requests.RequestException:
            if proc.poll() is not None:
                raise RuntimeError(Path("/tmp/comfy.log").read_text()[-4000:])
            time.sleep(0.5)
    t_ready = time.time()
    gpu = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                         capture_output=True, text=True).stdout.strip()
    out: dict[str, Any] = {"gpu": gpu, "comfy_start_s": round(t_ready - t_entry, 1), "jobs": {}}
    for name, png in jobs:
        r = requests.post(url + "/upload/image", files={"image": (f"{name}.png", png, "image/png")},
                          data={"type": "input", "overwrite": "true"})
        r.raise_for_status()
        g = json.loads(json.dumps(graph))
        g["img"]["inputs"]["image"] = r.json()["name"]
        t0 = time.time()
        pid = requests.post(url + "/prompt", json={"prompt": g, "client_id": uuid.uuid4().hex}).json()
        if "prompt_id" not in pid:
            raise RuntimeError(f"/prompt rejected: {json.dumps(pid)[:3000]}")
        pid = pid["prompt_id"]
        while True:
            h = requests.get(f"{url}/history/{pid}").json().get(pid, {})
            st = h.get("status", {})
            if st.get("completed"):
                break
            if st.get("status_str") == "error":
                raise RuntimeError(json.dumps(st)[:3000] + Path("/tmp/comfy.log").read_text()[-3000:])
            time.sleep(0.1)
        sec = round(time.time() - t0, 2)
        img = h["outputs"]["out"]["images"][0]
        data = requests.get(url + "/view", params=img).content
        its = re.findall(r"([0-9.]+)(s/it|it/s)\]", Path("/tmp/comfy.log").read_text())
        out["jobs"][name] = {"seconds": sec, "png": data, "speed": "".join(its[-1]) if its else None}
        print(name, sec, "s", flush=True)
    proc.terminate()
    out["total_in_container_s"] = round(time.time() - t_entry, 1)
    out["log_tail"] = Path("/tmp/comfy.log").read_text()[-2500:]
    return out


@app.function(image=serve_image, gpu=M["gpu"], cpu=M["cpu"], memory=M["memory_mb"], volumes={MODELS: vol},
              timeout=int(os.environ.get("TF_MODAL_SERVE_TIMEOUT_S") or M["serve_timeout_s"]),  # 05b: district modal_serve_timeout_s
              scaledown_window=M["scaledown_s"])
def serve(state: modal.Dict) -> None:
    """#3: headless ComfyUI behind a Modal tunnel, so 05b_ai_redraw.py --modal drives it like the local one
    (same checkerboard / inpaint / checks code). Publishes state["url"]; exits when state["stop"] is set."""
    import subprocess

    import requests

    epc = Path("/tmp/extra_models.yaml")
    epc.write_text(yaml.safe_dump({"modal": {"base_path": MODELS, **{k: k for k in M["weights"]}}}))
    log = open("/tmp/comfy.log", "w")
    proc = subprocess.Popen(["python", "main.py", "--listen", "0.0.0.0", "--port", "8188",
                             "--disable-auto-launch", "--extra-model-paths-config", str(epc)],
                            cwd=COMFY, stdout=log, stderr=subprocess.STDOUT)
    while True:
        try:
            requests.get("http://127.0.0.1:8188/system_stats", timeout=2).raise_for_status()
            break
        except requests.RequestException:
            if proc.poll() is not None:
                raise RuntimeError(Path("/tmp/comfy.log").read_text()[-4000:])
            time.sleep(0.5)
    with modal.forward(8188) as tunnel:
        state["url"] = tunnel.url
        print("tunnel", tunnel.url, flush=True)
        while not state.get("stop", False) and proc.poll() is None:
            time.sleep(1)
    proc.terminate()
    print(Path("/tmp/comfy.log").read_text()[-2000:])


# --- local side --------------------------------------------------------------------------------


def build_graph() -> dict[str, Any]:
    """T5C graph with GGUF loaders swapped for the plain (fp8 safetensors) ones, no style ref."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import ROOT

    a = CFG["ai_redraw"]
    ref, dn, pk = a["variants"][M["variant"]]
    assert ref is None, "modal test runs text-only variants"
    g = json.loads((ROOT / a["workflow"]).read_text("utf-8"))
    w = {k: Path(v[1]).name for k, v in M["weights"].items()}
    g["unet"] = {"class_type": "UNETLoader", "inputs": {"unet_name": w["diffusion_models"], "weight_dtype": "default"}}
    g["clip"] = {"class_type": "CLIPLoader", "inputs": {"clip_name": w["text_encoders"], "type": "qwen_image"}}
    g["vae"]["inputs"]["vae_name"] = w["vae"]
    g["lora"]["inputs"]["lora_name"] = w["loras"]
    g["shift"]["inputs"]["shift"] = a["shift"]
    g["pos"]["inputs"]["prompt"] = a[pk]
    del g["ref"], g["pos"]["inputs"]["image2"], g["neg"]["inputs"]["image2"]
    g["sample"]["inputs"].update(seed=CFG["seed"], steps=a["steps"], denoise=dn)
    return g


def preview(d: Path, t5c: Path, qa: Path) -> None:
    from PIL import Image, ImageDraw

    v = M["variant"]
    res = json.loads((d / "results.json").read_text("utf-8")) if (d / "results.json").exists() else {}
    s, rows = 560, []
    for c in M["crops"]:
        paths = [t5c / f"{c}__input.png", t5c / f"{c}__{v}.png", d / f"{c}__{v}.png"]
        if not all(p.exists() for p in paths):
            continue
        row = Image.new("RGB", (3 * s + 20, s + 26), (34, 34, 34))
        for k, p in enumerate(paths):
            row.paste(Image.open(p).convert("RGB").resize((s, s), Image.LANCZOS), (k * (s + 10), 26))
        m = res.get("runs", {}).get(c, {})
        lab = (f"{c}:  input  |  local Q3_K_M GGUF  |  Modal {res.get('gpu', '?')} fp8, {m.get('seconds', '?')} s, "
               f"edges local {m.get('edge_recall_local', '?')} / modal {m.get('edge_recall', '?')}")
        ImageDraw.Draw(row).text((4, 6), lab, fill=(240, 240, 240))
        rows.append(row)
    if rows:
        sheet = Image.new("RGB", (rows[0].width, rows[0].height * len(rows)))
        for k, r in enumerate(rows):
            sheet.paste(r, (0, k * r.height))
        sheet.save(qa / "t5E_preview.png")
        print("preview:", qa / "t5E_preview.png")


@app.local_entrypoint()
def main(download_weights: bool = False, force: bool = False, report: bool = False) -> None:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from PIL import Image

    from common import path
    from qa_t5c_redraw import faithfulness

    qa = path(CFG, "qa")
    t5c, d = qa / "t5C", qa / "t5E"
    d.mkdir(parents=True, exist_ok=True)
    v = M["variant"]
    if download_weights:
        t0 = time.time()
        print("download:", download.remote(), "wall", round(time.time() - t0, 1), "s")
        return
    if report:
        preview(d, t5c, qa)
        return
    todo = [c for c in M["crops"] if force or not (d / f"{c}__{v}.png").exists()]
    if not todo:
        print("nothing to do (--force to redo)")
        preview(d, t5c, qa)
        return
    jobs = [(c, (t5c / f"{c}__input.png").read_bytes()) for c in [M["warmup_crop"], *todo]]
    t0 = time.time()
    r = redraw.remote(build_graph(), jobs)
    wall = round(time.time() - t0, 1)
    print(r.pop("log_tail"))
    res: dict[str, Any] = {"gpu": r["gpu"], "wall_s": wall, "comfy_start_s": r["comfy_start_s"],
                           "total_in_container_s": r["total_in_container_s"], "runs": {}}
    for k, (c, _) in enumerate(jobs):
        j = r["jobs"][c]
        name = f"{c}__{v}" + ("__warmup" if k == 0 else "")
        (d / f"{name}.png").write_bytes(j["png"])
        if k == 0:
            res["cold_first_job_s"] = j["seconds"]
            continue
        inp = Image.open(t5c / f"{c}__input.png").convert("RGB")
        out = Image.open(d / f"{name}.png").convert("RGB")
        loc = Image.open(t5c / f"{c}__{v}.png").convert("RGB")
        m = {"seconds": j["seconds"], "speed": j["speed"], **faithfulness(inp, out, CFG)}
        m["edge_recall_local"] = faithfulness(inp, loc, CFG)["edge_recall"]
        res["runs"][c] = m
        print(c, m)
    warm = [m["seconds"] for m in res["runs"].values()]
    res["warm_s_per_tile"] = round(sum(warm) / len(warm), 2)
    (d / "results.json").write_text(json.dumps(res, indent=1), "utf-8")
    print({k: v for k, v in res.items() if k != "runs"})
    preview(d, t5c, qa)
