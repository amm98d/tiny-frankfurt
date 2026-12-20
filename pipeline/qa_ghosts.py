"""#24 ghost finder (owner 2026-12-12: "ghost effect again, in a lot of places"): replays the 20_city merge of every
max-level city tile where two or more districts meet and counts ghost px = px where two districts that drew different
things (blurred mean |RGB diff| >= qa_ghosts.diff) are BOTH visible (each >= qa_ghosts.share of the final colour):
see-through pylons, houses fading into fields, brown smears. Uses the merge settings of config city (so a config change
can be judged before any tile is re-made; --live = the merge of the 2026-12-10 rebuild = most live tiles).

  qa_ghosts.py                         whole city -> out/qa/ghosts/<tag>.json (per tile: ghost px + centre) + top list
  qa_ghosts.py --tag before --live
  qa_ghosts.py --tiles 40_60,41_60     only these max-level tiles
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from common import box_sum, load_config, path  # noqa: E402

city_mod = importlib.import_module("20_city")


def shares(city: Any, box: tuple[int, int, int, int]) -> list[tuple[str, np.ndarray, np.ndarray]]:
    """Same maths as City.compose (priority + ghost_cut), but keeps each district's final weight: [(d, w, px)]."""
    c = city.c
    w, h = box[2] - box[0], box[3] - box[1]
    acc = np.zeros((h, w, 3), np.float32)
    wsum = np.zeros((h, w), np.float32)
    cut = c.get("ghost_cut") if c.get("priority") else None
    out: list[tuple[str, np.ndarray, np.ndarray]] = []
    for d in city.order():
        st = city.state["districts"][d]
        cover = [tuple(r) for r in st["cover"]]
        if not city_mod.meets(box, cover):
            continue
        wt = city_mod.weight(cover, box, city.F)
        ox, oy = st["origin"]
        im = city.img(d)
        a0, b0 = max(box[0] - ox, 0), max(box[1] - oy, 0)
        a1, b1 = min(box[2] - ox, im.width), min(box[3] - oy, im.height)
        if a0 >= a1 or b0 >= b1:
            continue
        reg = im.crop(a0, b0, a1 - a0, b1 - b0)
        px = np.zeros((h, w, 3), np.float32)
        sl = (slice(b0 + oy - box[1], b1 + oy - box[1]), slice(a0 + ox - box[0], a1 + ox - box[0]))
        px[sl] = np.ndarray((b1 - b0, a1 - a0, 3), np.uint8, reg.write_to_memory())
        wd = np.zeros((h, w), np.float32)
        wd[sl] = wt if isinstance(wt, float) else wt[sl]
        if not c.get("priority"):
            ws = wd
        else:
            gf: np.ndarray | float = 1.0
            if cut:
                before = wsum.copy()
                gf = city.ghost_cut(cut, acc, wsum, px, wd)
                f = np.where(before > 0, wsum / np.maximum(before, 1e-6), 0)
                out = [(o, ow * f, opx) for o, ow, opx in out]
            ws = wd * np.clip(1 - wsum, 0, 1) * gf
        acc += px * ws[..., None]
        wsum += ws
        out.append((d, ws, px))
    return out


def ghost_map(parts: list[tuple[str, np.ndarray, np.ndarray]], g: dict[str, Any]) -> tuple[np.ndarray, list[str]]:
    """Bool map of ghost px + the district pair names that make most of them."""
    tot = sum(p[1] for p in parts)
    tot = np.maximum(tot, 1e-6)
    S = np.stack([p[1] / tot for p in parts])               # (n, h, w) final shares
    o = np.argsort(-S, axis=0)
    ia, ib = o[0], o[1]
    sa = np.take_along_axis(S, ia[None], 0)[0]
    sb = np.take_along_axis(S, ib[None], 0)[0]
    P = np.stack([p[2] for p in parts])
    pa = np.take_along_axis(P, ia[None, ..., None], 0)[0]
    pb = np.take_along_axis(P, ib[None, ..., None], 0)[0]
    r = g["blur_px"]
    dif = box_sum(np.abs(pa - pb).mean(-1), r) / (2 * r + 1) ** 2
    mix = (sb >= g["share"]) & (sa >= g["share"])
    w = g["wide_px"]   # a see-through area, not the short step of a ghost cut: mixed over a (2w+1)^2 box around the px
    mix &= box_sum(mix, w) >= 0.9 * (2 * w + 1) ** 2
    m = mix & (dif >= g["diff"])
    pairs: list[str] = []
    if m.any():
        key = ia[m] * 64 + ib[m]
        v, n = np.unique(key, return_counts=True)
        for k in v[np.argsort(-n)][:2]:
            pairs.append(f"{parts[k // 64][0]}+{parts[k % 64][0]}")
    return m, pairs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tag", default="now")
    ap.add_argument("--live", action="store_true", help="merge as the 2026-12-10 rebuild (ghost_cut diff 5..12, no cross)")
    ap.add_argument("--tiles", default="", help="x_y,... max-level tiles (default: every tile where districts meet)")
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--set", default="", help="try merge settings first: ghost_cut.diff_lo=2,ghost_cut.cross=0,...")
    ap.add_argument("--from", dest="src", default="", help="only the tiles of an earlier report (out/qa/ghosts/<tag>.json)")
    args = ap.parse_args()
    cfg = load_config()
    c, g = cfg["city"], cfg["qa_ghosts"]
    if args.live:
        c["ghost_cut"].update(diff_lo=5, diff_hi=12, cross=0)
    for kv in filter(None, args.set.split(",")):
        k, v = kv.split("=", 1)
        *pre, last = k.split(".")
        node = c
        for p in pre:
            node = node[p]
        node[last] = float(v)
    city = city_mod.City(cfg, c["name"], c["style"])
    fr = city.state["frame"]
    city.fx, city.fy, city.W, city.H = fr
    city.L = int(np.ceil(np.log2(max(city.W, city.H))))
    ax, ay = city.state["anchor"]["origin"]
    T = city.T
    if args.src:
        tiles = [tuple(int(v) for v in r["tile"].split("_")) for r in json.loads((path(cfg, "qa") / "ghosts" / f"{args.src}.json").read_text("utf-8"))
                 if r["px"] >= g["spot_px"]]
    elif args.tiles:
        tiles = [tuple(int(v) for v in t.split("_")) for t in args.tiles.split(",")]
    else:
        tiles = sorted(city.overlap_tiles())
    print(f"{len(tiles)} tiles to check", flush=True)

    def one(t: tuple[int, int]) -> dict[str, Any] | None:
        x, y = t
        m = g["blur_px"]
        box = (x * T + city.fx - m, y * T + city.fy - m, (x + 1) * T + city.fx + m, (y + 1) * T + city.fy + m)
        parts = shares(city, box)
        if len(parts) < 2:
            return None
        gm, pairs = ghost_map(parts, g)
        gm = gm[m:-m, m:-m]
        n = int(gm.sum())
        if not n:
            return None
        yy, xx = np.nonzero(gm)
        cx, cy = x * T + city.fx + int(xx.mean()) - ax, y * T + city.fy + int(yy.mean()) - ay
        return {"tile": f"{x}_{y}", "px": n, "at": f"{cx},{cy},1", "pairs": pairs}

    res: list[dict[str, Any]] = []
    with ThreadPoolExecutor(c["workers"]) as ex:
        for i, r in enumerate(ex.map(one, tiles)):
            if r:
                res.append(r)
            if i % 500 == 499:
                print(f"  {i + 1}/{len(tiles)}", flush=True)
    res.sort(key=lambda r: -r["px"])
    od = path(cfg, "qa") / "ghosts"
    od.mkdir(parents=True, exist_ok=True)
    (od / f"{args.tag}.json").write_text(json.dumps(res, indent=1), "utf-8")
    bad = [r for r in res if r["px"] >= g["spot_px"]]
    print(f"{args.tag}: {len(res)} tiles with ghost px, {len(bad)} spots >= {g['spot_px']} px, total {sum(r['px'] for r in res)} px")
    for r in res[:args.top]:
        print(f"  {r['tile']:>8} {r['px']:>7} px  ?at={r['at']}  {' '.join(r['pairs'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
