"""tiny-frankfurt ComfyUI nodes (T5D): save / load CONDITIONING to a .pt file.

Lets the AI redraw run in two ComfyUI sessions: session A only loads the text encoder (encode all
tiles -> .pt), session B only loads the diffusion model (sample all tiles). With 16 GB RAM both
models in one session crash on the model swap. Copied into ComfyUI/custom_nodes by
pipeline/05b_ai_redraw.py (source of truth = this file in the repo).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import torch


def _cpu(x: Any) -> Any:
    if isinstance(x, torch.Tensor):
        return x.detach().cpu()
    if isinstance(x, dict):
        return {k: _cpu(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return type(x)(_cpu(v) for v in x)
    return x


class TFSaveConditioning:
    @classmethod
    def INPUT_TYPES(cls) -> dict:
        return {"required": {"conditioning": ("CONDITIONING",), "path": ("STRING", {"default": ""})}}

    RETURN_TYPES = ()
    FUNCTION = "save"
    OUTPUT_NODE = True
    CATEGORY = "tiny_frankfurt"

    def save(self, conditioning: Any, path: str) -> dict:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        torch.save(_cpu(conditioning), tmp)
        tmp.replace(p)
        return {"ui": {"text": [str(p)]}}


class TFLoadConditioning:
    @classmethod
    def INPUT_TYPES(cls) -> dict:
        return {"required": {"path": ("STRING", {"default": ""})}}

    RETURN_TYPES = ("CONDITIONING",)
    FUNCTION = "load"
    CATEGORY = "tiny_frankfurt"

    @classmethod
    def IS_CHANGED(cls, path: str) -> float:
        p = Path(path)
        return p.stat().st_mtime if p.exists() else 0.0

    def load(self, path: str) -> tuple:
        return (torch.load(path, map_location="cpu", weights_only=False),)


NODE_CLASS_MAPPINGS = {"TFSaveConditioning": TFSaveConditioning, "TFLoadConditioning": TFLoadConditioning}
