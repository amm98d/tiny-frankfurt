"""Stitch styled squares into one district mosaic (T50, pyvips, streaming: never all in RAM).

Reads out/styled/<style>/<id>.png (03_render.py --style <style>) + out/render/<id>.json (frame.px_window
= place in the global image). Each square gets a weight ramping 0 -> 1 over config stitch.feather_px from
its window edges; mosaic = sum(w * img) / sum(w). Cropped to the largest rectangle fully covered by
windows (cuts the stair-step edges); #24 city batches (config city.union_crop or district union_crop: true) keep the
bbox of all windows instead (no gaps between batches), px outside every window black, cover_px = the windows as rects.
Writes out/mosaic/<district>_<style>.tif (+ .json: crop origin
in the global image, squares, overlap diffs).
"""
from __future__ import annotations

import json
import sys
from itertools import combinations
from pathlib import Path
from typing import Any

import pyvips

from common import base_args, load_config, merge_rects, path, resolve_squares

Rect = tuple[int, int, int, int]  # x0, y0, x1, y1 (global px, exclusive end)


def covered_rect(wins: list[Rect]) -> Rect:
    """Largest-area axis-aligned rectangle inside the union of windows, on the grid of window edges.
    #20: histogram stack per row band (the old brute force was O(n^6): hours for ~40 squares)."""
    xs = sorted({v for w in wins for v in (w[0], w[2])})
    ys = sorted({v for w in wins for v in (w[1], w[3])})
    nx = len(xs) - 1
    hgt = [0] * nx  # px height of the covered run of cells ending at the current row band, per column cell
    best, area = (0, 0, 0, 0), -1
    for j in range(len(ys) - 1):
        y = ys[j]
        for i in range(nx):
            covered = any(w[0] <= xs[i] < w[2] and w[1] <= y < w[3] for w in wins)
            hgt[i] = hgt[i] + ys[j + 1] - y if covered else 0
        stack: list[tuple[int, int]] = []  # (first column cell, height)
        for i in range(nx + 1):
            h = hgt[i] if i < nx else 0
            start = i
            while stack and stack[-1][1] >= h:
                s, sh = stack.pop()
                if sh > 0 and (xs[i] - xs[s]) * sh > area:
                    best, area = (xs[s], ys[j + 1] - sh, xs[i], ys[j + 1]), (xs[i] - xs[s]) * sh
                start = s
            stack.append((start, h))
    return best


def ramp(n: int, feather: int, horizontal: bool) -> pyvips.Image:
    """1-px strip: weight min(d + 0.5, feather) / feather, d = distance to the nearer end (never 0)."""
    xyz = pyvips.Image.xyz(n, 1) if horizontal else pyvips.Image.xyz(1, n)
    d = xyz[0] if horizontal else xyz[1]
    d = (d < n - 1 - d).ifthenelse(d, n - 1 - d) + 0.5
    return (d > feather).ifthenelse(feather, d) / feather


def weight(w: int, h: int, feather: int) -> pyvips.Image:
    wx = ramp(w, feather, True).replicate(1, h)
    wy = ramp(h, feather, False).replicate(w, 1)
    return (wx * wy).cast("float")


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--style", help="style variant (default style.active)")
    args = ap.parse_args()
    cfg = load_config()
    style = args.style or cfg["style"]["active"]
    name = f"{args.district or 'tiles'}_{style}"
    squares = resolve_squares(cfg, args)
    src = path(cfg, "styled") / style
    pngs = {s: src / f"{s}.png" for s in squares}
    jsons = {s: path(cfg, "render") / f"{s}.json" for s in squares}
    missing = [str(p) for p in [*pngs.values(), *jsons.values()] if not p.exists()]
    if missing:
        print(f"missing: {', '.join(missing)}\n  run: 03_render.py --restyle --style {style} ...")
        return 1
    out_dir = path(cfg, "mosaic")
    out_dir.mkdir(parents=True, exist_ok=True)
    tif, meta_path = out_dir / f"{name}.tif", out_dir / f"{name}.json"
    newest = max(p.stat().st_mtime for p in [*pngs.values(), *jsons.values()])
    if tif.exists() and meta_path.exists() and tif.stat().st_mtime > newest and not args.force:
        print(f"skip {tif.name} (up to date)")
        return 0

    feather = cfg["stitch"]["feather_px"]
    win: dict[str, Rect] = {}
    for s in squares:
        x0, y0, w, h = json.loads(jsons[s].read_text("utf-8"))["frame"]["px_window"]
        win[s] = (x0, y0, x0 + w, y0 + h)
    union = bool(args.district) and (args.district in cfg.get("city", {}).get("union_crop", [])
                                     or bool(cfg["districts"].get(args.district, {}).get("union_crop")))
    if union:   # #24: bbox of all windows; wsum = 0 outside them -> black (cover_px says where real px are)
        cx0, cy0 = min(w[0] for w in win.values()), min(w[1] for w in win.values())
        cx1, cy1 = max(w[2] for w in win.values()), max(w[3] for w in win.values())
    else:
        cx0, cy0, cx1, cy1 = covered_rect(list(win.values()))
    cw, ch = cx1 - cx0, cy1 - cy0

    acc: pyvips.Image | None = None
    wsum: pyvips.Image | None = None
    imgs: dict[str, pyvips.Image] = {}
    for s in squares:
        x0, y0, x1, y1 = win[s]
        if x1 <= cx0 or x0 >= cx1 or y1 <= cy0 or y0 >= cy1:  # #24: odd batch shapes: square outside the crop
            print(f"{s}: outside the crop rectangle, not in this mosaic")
            continue
        img = pyvips.Image.new_from_file(str(pngs[s]))
        img = (img.flatten() if img.hasalpha() else img)[0:3]
        if (img.width, img.height) != (x1 - x0, y1 - y0):
            print(f"{s}: png size {img.width}x{img.height} != px_window")
            return 1
        imgs[s] = img
        wt = weight(img.width, img.height, feather)
        # place in the crop canvas (embed pads with 0 = no contribution)
        part = (img.cast("float") * wt).embed(x0 - cx0, y0 - cy0, cw, ch)
        wpart = wt.embed(x0 - cx0, y0 - cy0, cw, ch)
        acc = part if acc is None else acc + part
        wsum = wpart if wsum is None else wsum + wpart
    assert acc is not None and wsum is not None
    if union:
        wsum = (wsum > 0).ifthenelse(wsum, 1.0)   # no window: 0 / 1 = black
    mosaic = (acc / wsum + 0.5).cast("uchar").copy(interpretation="srgb")

    # overlap diff per neighbour pair (seam sanity check, T53 does the full score)
    diffs: dict[str, float] = {}
    for a, b in combinations(list(imgs), 2):
        ox0, oy0 = max(win[a][0], win[b][0]), max(win[a][1], win[b][1])
        ox1, oy1 = min(win[a][2], win[b][2]), min(win[a][3], win[b][3])
        if ox1 - ox0 > 0 and oy1 - oy0 > 0:
            ca = imgs[a].crop(ox0 - win[a][0], oy0 - win[a][1], ox1 - ox0, oy1 - oy0)
            cb = imgs[b].crop(ox0 - win[b][0], oy0 - win[b][1], ox1 - ox0, oy1 - oy0)
            diffs[f"{a}/{b}"] = round((ca.cast("float") - cb.cast("float")).abs().avg(), 3)

    t = cfg["stitch"]["tiff"]
    tmp = tif.with_suffix(".tmp.tif")
    mosaic.tiffsave(str(tmp), compression=t["compression"], tile=True, tile_width=t["tile_px"],
                    tile_height=t["tile_px"], bigtiff=True)
    tmp.replace(tif)
    meta: dict[str, Any] = {"style": style, "squares": list(imgs), "origin_px": [cx0, cy0], "size_px": [cw, ch],
                            "feather_px": feather, "overlap_mean_diff": diffs}
    if union:
        meta["cover_px"] = [[a - cx0, b - cy0, c - cx0, d - cy0] for a, b, c, d in merge_rects(list(win.values()))]
    meta_path.write_text(json.dumps(meta, indent=1), "utf-8")
    print(f"{tif.name}: {cw}x{ch} px, overlap mean diff /255: {diffs}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
