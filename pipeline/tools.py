"""External tool lookup. Stdlib only (00_check_env imports this before packages exist)."""
from __future__ import annotations

import shutil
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
