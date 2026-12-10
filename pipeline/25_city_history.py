"""#30 history for the whole city: every district's 19_history output merged into one city layer (web/history.js).

reads  out/tiles/<city>_<style>/<city>_<style>.json (20_city manifest: district origins in map px, content box)
       out/tiles/<d>_history/ (19_history: history.json + blocks/) for every merged district that has one
writes out/tiles/<city>_history/  history.json (content-box px, like the city lines) + blocks/ (full-res code blocks)
       + mid/ (the same blocks at 1/mid_factor, fetched by view when half zoomed in) + lo.png (whole city at
       1/lo_factor: small enough to sit on the GPU while the slider is open; history.js draws it per block)
Overlaps: the earlier district (city merge order) wins where it has a building px; the others fill the rest (codes of
the same building agree: same 3D data, same projection). Landmark notes merged (earlier wins); key moments = the
anchor's (owner-checked camera boxes) + other districts' moments the anchor does not have (boxes moved to map px).
Slider scale (hist) from the dated buildings of all districts, overlaps counted once.
Skips when the inputs (district history keys + manifest) are unchanged (--force = again).
Usage: 25_city_history.py --district city
"""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent))
from common import base_args, load_config, path  # noqa: E402


def down(a: np.ndarray, f: int, share: float) -> np.ndarray:
    """Code picture 1/f: per f x f cell the median year code of its building px (with that px's plot code), when
    buildings cover at least share of the cell, else 0. (A centre sample loses most small houses at 1/16.)"""
    h, w = a.shape[:2]
    H, W = -(-h // f), -(-w // f)
    b = np.zeros((H * f, W * f, 3), np.uint8)
    b[:h, :w] = a
    cells = b.reshape(H, f, W, f, 3).transpose(0, 2, 1, 3, 4).reshape(H, W, f * f, 3)
    r = cells[..., 0].astype(np.int32)
    n = (r > 0).sum(-1)
    order = np.argsort(np.where(r > 0, r, 999), axis=-1, kind="stable")
    pick = np.take_along_axis(order, (n // 2)[..., None], -1)
    out = np.take_along_axis(cells, pick[..., None], 2)[:, :, 0]
    out[n < share * f * f] = 0
    return out


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    cfg = load_config()
    name = args.district or cfg["city"]["name"]
    hc = cfg["history"]["city"]
    style = cfg["city"]["style"]
    tiles = path(cfg, "tiles")
    man_f = tiles / f"{name}_{style}" / f"{name}_{style}.json"
    if not man_f.exists():
        print(f"no city pyramid {name}_{style}: run 20_city.py --district all")
        return 1
    man = json.loads(man_f.read_text("utf-8"))
    bx0, by0, bx1, by1 = man["box"]
    src = []   # (district, origin map px, history.json, dir) in merge order
    for d in man["districts"]:
        hd = tiles / f"{d['name']}_history"
        if (hd / "history.json").exists():
            src.append((d["name"], d["origin"], json.loads((hd / "history.json").read_text("utf-8")), hd))
    if not src:
        print("no <district>_history folders: run 19_history.py first")
        return 1
    out = tiles / f"{name}_history"
    sig = [hashlib.sha1(man_f.read_bytes()).hexdigest()[:12], [[n, h["key"]] for n, _, h, _ in src],
           hc["lo_factor"], hc["mid_factor"], hc["down_share"], 2]
    oj = out / "history.json"
    if oj.exists() and not args.force and json.loads(oj.read_text("utf-8")).get("sig") == sig:
        print(f"{oj}: up to date")
        return 0
    first = src[0][2]
    K, B, LF, MF = first["scale"], first["block_px"], hc["lo_factor"], hc["mid_factor"]
    assert all(h["scale"] == K and h["block_px"] == B and h["code_years"] == first["code_years"] for _, _, h, _ in src), \
        "districts made with different history settings: rerun 19_history"
    assert B % LF == 0 and B % MF == 0
    W, H = bx1 - bx0, by1 - by0
    CW, CH = math.ceil(W / K), math.ceil(H / K)
    nbx, nby = math.ceil(CW / B), math.ceil(CH / B)
    # city block -> district blocks over it: (rank, file, x, y = district block's top left in city code px)
    over: dict[tuple[int, int], list[tuple[int, Path, int, int]]] = {}
    for rank, (d, org, h, hd) in enumerate(src):
        dx, dy = round((org[0] - bx0) / K), round((org[1] - by0) / K)
        for i, j in h["blocks"]:
            x, y = dx + i * B, dy + j * B
            for cx in range(max(0, x // B), min(nbx, (x + B - 1) // B + 1)):
                for cy in range(max(0, y // B), min(nby, (y + B - 1) // B + 1)):
                    over.setdefault((cx, cy), []).append((rank, hd / "blocks" / f"{i}_{j}.png", x, y))
    if out.exists():
        shutil.rmtree(out)
    for sub in ("blocks", "mid"):
        (out / sub).mkdir(parents=True)
    lo = np.zeros((math.ceil(CH / LF), math.ceil(CW / LF), 3), np.uint8)
    cache: dict[Path, np.ndarray] = {}
    blocks = []
    for (cx, cy), parts in sorted(over.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        dest = np.zeros((B, B, 3), np.uint8)
        for rank, f, x, y in sorted(parts, key=lambda p: p[0]):
            if not f.exists():
                continue
            if f not in cache:
                if len(cache) > 64:
                    cache.clear()
                cache[f] = np.asarray(Image.open(f).convert("RGB"))
            a = cache[f]
            ox, oy = x - cx * B, y - cy * B   # district block's top left in this city block
            sx0, sy0 = max(0, -ox), max(0, -oy)
            ex0, ey0 = max(0, ox), max(0, oy)
            w, h = min(a.shape[1] - sx0, B - ex0), min(a.shape[0] - sy0, B - ey0)
            if w <= 0 or h <= 0:
                continue
            s = a[sy0:sy0 + h, sx0:sx0 + w]
            t = dest[ey0:ey0 + h, ex0:ex0 + w]
            m = (t[:, :, 0] == 0) & (s[:, :, 0] > 0)
            t[m] = s[m]
        w, h = min(B, CW - cx * B), min(B, CH - cy * B)
        dest = dest[:h, :w]
        if not dest[:, :, 0].any():
            continue
        blocks.append([cx, cy])
        Image.fromarray(dest, "RGB").save(out / "blocks" / f"{cx}_{cy}.png", optimize=True)
        Image.fromarray(down(dest, MF, hc["down_share"]), "RGB").save(out / "mid" / f"{cx}_{cy}.png", optimize=True)
        sm = down(dest, LF, hc["down_share"])
        lo[cy * B // LF: cy * B // LF + sm.shape[0], cx * B // LF: cx * B // LF + sm.shape[1]] = sm
    Image.fromarray(lo, "RGB").save(out / "lo.png", optimize=True)
    # slider scale: dated buildings of every district once (map px, same year = one where districts overlap)
    cy_ = first["code_years"]

    def code_of(y: int) -> int:
        for v in range(2, len(cy_)):
            if cy_[v] and cy_[v][0] <= y <= cy_[v][1]:
                return v
        return 1
    seen, hist = set(), [0] * 256
    for _, org, h, _ in src:
        for b in h.get("buildings", []):
            k = (round((b["x"] + org[0]) / 8), round((b["yy"] + org[1]) / 8), b["y"])
            if k in seen:
                continue
            seen.add(k)
            hist[code_of(b["y"])] += 1
    marks: dict[str, Any] = {}
    for _, _, h, _ in src:
        for k, v in h["landmarks"].items():
            marks.setdefault(k, v)
    moments = [dict(m) for m in src[0][2].get("moments", [])]
    have = {m["at"] for m in moments}
    for _, org, h, _ in src[1:]:
        for m in h.get("moments", []):
            if m["at"] in have:
                continue
            have.add(m["at"])
            b = m["box"]
            moments.append({**m, "box": [b[0] + org[0], b[1] + org[1], b[2] + org[0], b[3] + org[1]]})
    moments.sort(key=lambda m: m["at"])
    cov: dict[str, Any] = {}
    for _, _, h, _ in src:
        for k, v in h["coverage"].items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                cov[k] = cov.get(k, 0) + v
    for k in ("dated_share", "dated_px_share_of_buildings"):
        cov.pop(k, None)
    cov["districts"] = [n for n, *_ in src]
    key = hashlib.sha1(json.dumps(sig).encode()).hexdigest()[:12]
    data = {"v": 2, "key": key, "sig": sig, "district": name, "size": [W, H], "origin_map_px": [bx0, by0], "scale": K,
            "block_px": B, "lo_factor": LF, "mid_factor": MF, "code_size": [CW, CH], "code_years": cy_, "blocks": blocks,
            "hist": hist, "ui": first["ui"], "landmarks": marks, "moments": moments, "moments_px": "map",
            "coverage": cov, "credits": first["credits"]}
    oj.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), "utf-8")
    print(f"{name}_history: {len(src)} districts ({', '.join(n for n, *_ in src)}), {CW}x{CH} code px, "
          f"{len(blocks)} blocks, lo {lo.shape[1]}x{lo.shape[0]}, {sum(hist)} dated buildings, {len(marks)} landmark notes, "
          f"{len(moments)} moments")
    return 0


if __name__ == "__main__":
    sys.exit(main())
