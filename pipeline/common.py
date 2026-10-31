"""Shared helpers: config, grid, CLI args."""
from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "project.yaml"
SQUARE_RE = re.compile(r"^x(-?\d+)_y(-?\d+)$")

Bbox = tuple[float, float, float, float]  # min_x, min_y, max_x, max_y (EPSG:25832)


def load_config() -> dict[str, Any]:
    with CONFIG_PATH.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def path(cfg: dict[str, Any], key: str) -> Path:
    """Absolute path for a key in cfg['paths']."""
    return ROOT / cfg["paths"][key]


def base_args(description: str) -> argparse.ArgumentParser:
    """Standard pipeline CLI: --district / --tiles and --force."""
    p = argparse.ArgumentParser(description=description)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--district", help="district name from config")
    g.add_argument("--tiles", help="comma-separated square IDs, e.g. x21_y15,x22_y15")
    p.add_argument("--force", action="store_true", help="redo work already done")
    return p


def square_bbox(cfg: dict[str, Any], square_id: str) -> Bbox:
    m = SQUARE_RE.match(square_id)
    if not m:
        raise ValueError(f"bad square id: {square_id}")
    c, r = int(m[1]), int(m[2])
    g = cfg["grid"]
    s = g["square_size_m"]
    x0, y0 = g["origin_x"] + c * s, g["origin_y"] + r * s
    return (x0, y0, x0 + s, y0 + s)


def district_squares(cfg: dict[str, Any], name: str) -> list[str]:
    """Square IDs inside a district bbox (bbox is snapped to the grid)."""
    g = cfg["grid"]
    s = g["square_size_m"]
    b = cfg["districts"][name]["bbox"]
    c0, c1 = (b[0] - g["origin_x"]) // s, (b[2] - g["origin_x"]) // s
    r0, r1 = (b[1] - g["origin_y"]) // s, (b[3] - g["origin_y"]) // s
    return [f"x{c}_y{r}" for r in range(int(r0), int(r1)) for c in range(int(c0), int(c1))]


def resolve_squares(cfg: dict[str, Any], args: argparse.Namespace) -> list[str]:
    if args.district:
        return district_squares(cfg, args.district)
    return [t.strip() for t in args.tiles.split(",") if t.strip()]


def union_bbox(boxes: list[Bbox], margin: float = 0.0) -> Bbox:
    return (
        min(b[0] for b in boxes) - margin,
        min(b[1] for b in boxes) - margin,
        max(b[2] for b in boxes) + margin,
        max(b[3] for b in boxes) + margin,
    )


def intersects(a: Bbox, b: Bbox) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]
