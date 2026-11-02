"""External tool lookup. Stdlib only (00_check_env imports this before packages exist)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

BLENDER_GLOB = "Blender Foundation/Blender */blender.exe"


def find_blender() -> str | None:
    """Blender on PATH, else the newest default Windows install (system or per-user)."""
    if exe := shutil.which("blender"):
        return exe
    for root in (Path("C:/Program Files"), Path.home() / "AppData/Local/Programs"):
        hits = sorted(root.glob(BLENDER_GLOB))
        if hits:
            return str(hits[-1])
    return None


def comfy_dir(cfg: dict) -> Path:
    """ComfyUI portable folder from config `comfy.install_dir` ({LOCALAPPDATA} expanded)."""
    local = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))
    return Path(cfg["comfy"]["install_dir"].replace("{LOCALAPPDATA}", local))


def comfy_url(cfg: dict) -> str:
    if cfg["comfy"].get("url"):  # #3: remote ComfyUI (Modal tunnel, 05b_ai_redraw.py --modal)
        return cfg["comfy"]["url"].rstrip("/")
    return f"http://{cfg['comfy']['host']}:{cfg['comfy']['port']}"


def comfy_alive(cfg: dict) -> dict | None:
    """GET /system_stats, or None if no server answers."""
    remote = bool(cfg["comfy"].get("url"))
    req = urllib.request.Request(comfy_url(cfg) + "/system_stats", headers={"User-Agent": "tiny-frankfurt"})
    for _ in range(5 if remote else 1):  # Modal tunnel: first requests can be slow / refused for a moment
        try:
            with urllib.request.urlopen(req, timeout=30 if remote else 5) as r:
                return json.load(r)
        except (OSError, ValueError) as e:
            if remote:
                print("  comfy_alive:", e, flush=True)
                time.sleep(3)
    return None


def start_comfy(cfg: dict, log: Path | None = None, extra: list[str] | None = None) -> subprocess.Popen | None:
    """Start ComfyUI headless (embedded Python) unless already running; wait until it answers.

    Returns the process (caller stops it with stop_comfy) or None if a server was already up.
    """
    if comfy_alive(cfg):
        return None
    root = comfy_dir(cfg)
    py = root / "python_embeded" / "python.exe"
    if not py.exists():
        raise FileNotFoundError(f"ComfyUI not found at {root} (see INIT.md setup)")
    c = cfg["comfy"]
    cmd = [str(py), "-s", "ComfyUI/main.py", "--listen", c["host"], "--port", str(c["port"]),
           "--disable-auto-launch", "--windows-standalone-build", *(extra or [])]
    out = open(log, "w", encoding="utf-8") if log else subprocess.DEVNULL
    proc = subprocess.Popen(cmd, cwd=root, stdout=out, stderr=subprocess.STDOUT)
    deadline = time.time() + c["start_timeout_s"]
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"ComfyUI exited early (code {proc.returncode}), see {log}")
        if comfy_alive(cfg):
            return proc
        time.sleep(2)
    proc.kill()
    raise TimeoutError("ComfyUI did not answer in time")


def stop_comfy(proc: subprocess.Popen | None) -> None:
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
