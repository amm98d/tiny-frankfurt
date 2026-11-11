"""#16: Modal side of the style LoRA training (driven by pipeline/18_lora_train.py, ephemeral app).

download(): HF base model (config lora_train.base_repo) -> volume, CPU container.
train(job_yaml): ostris ai-toolkit on a GPU, checkpoints -> volume; soft stop after train_budget_s (last checkpoint
counts), hard stop = Modal timeout train_timeout_s. Config lora_train.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import modal
import yaml

_LOCAL_CFG = Path(__file__).resolve().parent.parent / "config" / "project.yaml"
_REMOTE_CFG = "/cfg/project.yaml"
CFG: dict[str, Any] = yaml.safe_load((_LOCAL_CFG if _LOCAL_CFG.exists() else Path(_REMOTE_CFG)).read_text("utf-8"))
T: dict[str, Any] = CFG["lora_train"]
VOL = "/vol"
AITK = "/aitk"
BASE_DIR = f"{VOL}/base/{T['base_repo'].split('/')[-1]}"

app = modal.App(T["app"])
vol = modal.Volume.from_name(T["volume"], create_if_missing=True)

dl_image = modal.Image.debian_slim(python_version=T["python"]).pip_install("huggingface_hub[hf_xet]", "pyyaml")
_t = T["torch"]
train_image = (modal.Image.debian_slim(python_version=T["python"])
               .apt_install("git", "libgl1", "libglib2.0-0", "ffmpeg")
               .pip_install(f"torch=={_t['torch']}", f"torchvision=={_t['torchvision']}",
                            f"torchaudio=={_t['torchaudio']}", index_url=_t["index"])
               .run_commands(f"git clone https://github.com/ostris/ai-toolkit {AITK}",
                             f"cd {AITK} && git checkout {T['aitk_ref']}",
                             f"cd {AITK} && pip install -r requirements.txt")
               .pip_install("pyyaml")
               .env({"HF_HOME": f"{VOL}/hf", "PYTHONUNBUFFERED": "1", "TQDM_MININTERVAL": "20"}))
if _LOCAL_CFG.exists():
    dl_image = dl_image.add_local_file(_LOCAL_CFG, _REMOTE_CFG)
    train_image = train_image.add_local_file(_LOCAL_CFG, _REMOTE_CFG)


@app.function(image=dl_image, volumes={VOL: vol}, cpu=4, memory=4096, timeout=T["download_timeout_s"])
def download() -> dict[str, Any]:
    """Base model -> volume (skips when the marker file is there)."""
    from huggingface_hub import snapshot_download

    mark = Path(BASE_DIR) / ".done"
    if mark.exists():
        return {"skipped": True}
    t0 = time.time()
    snapshot_download(T["base_repo"], local_dir=BASE_DIR)
    size = sum(f.stat().st_size for f in Path(BASE_DIR).rglob("*") if f.is_file())
    mark.write_text("ok")
    vol.commit()
    return {"seconds": round(time.time() - t0, 1), "gb": round(size / 1e9, 1)}


@app.function(image=train_image, gpu=T["gpu"], cpu=T["cpu"], memory=T["memory_mb"], volumes={VOL: vol},
              timeout=T["train_timeout_s"])
def train(job_yaml: str, budget_s: int) -> dict[str, Any]:
    """Run ai-toolkit on job_yaml; kill it after budget_s (soft stop). Returns timings + log tail."""
    import re
    import subprocess

    t0 = time.time()
    job = Path("/tmp/job.yaml")
    job.write_text(job_yaml)
    gpu = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                         capture_output=True, text=True).stdout.strip()
    print("gpu", gpu, flush=True)
    log = open("/tmp/train.log", "w")
    proc = subprocess.Popen(["python", "run.py", str(job)], cwd=AITK, stdout=log, stderr=subprocess.STDOUT)
    last_commit, seen, stopped = time.time(), 0, False
    first_step_t = None
    while proc.poll() is None:
        time.sleep(10)
        txt = Path("/tmp/train.log").read_text(errors="replace")
        new = txt[seen:]
        seen = len(txt)
        for part in re.split(r"[\r\n]+", new):  # tqdm uses \r: print the latest progress pieces only
            if part.strip():
                print(part[-300:], flush=True)
        if first_step_t is None and re.search(r"\b1/\d+ \[", txt):
            first_step_t = time.time() - t0
        if time.time() - last_commit > T["commit_every_s"]:
            vol.commit()
            last_commit = time.time()
        if time.time() - t0 > budget_s:
            print(f"soft stop after {budget_s} s", flush=True)
            proc.terminate()
            try:
                proc.wait(60)
            except subprocess.TimeoutExpired:
                proc.kill()
            stopped = True
            break
    log.close()
    vol.commit()
    txt = Path("/tmp/train.log").read_text(errors="replace")
    speeds = re.findall(r"([0-9.]+)(s/it|it/s)", txt)
    return {"gpu": gpu, "returncode": proc.returncode, "soft_stopped": stopped, "seconds": round(time.time() - t0, 1),
            "first_step_s": round(first_step_t, 1) if first_step_t else None,
            "last_speed": "".join(speeds[-1]) if speeds else None, "log_tail": txt[-6000:]}
