"""#24 baked-in ghost finder (owner 2026-12-16: see-through / doubled houses inside ONE area's own drawing, e.g. north at
the centre border, Schwanheim). 05b pastes each AI window over the canvas with a feather (blend_px, late windows
late_blend_px = 160 px): where the new window drew other things than the picture under it, the feather is a wide
cross-fade = two pictures at once. This finds them in the 05b output (<d>_AI.tif): per window W and each other picture B
under it (overlapping own windows, ai_base canvases), px where the final picture F is a mix A + w (B - A) of the two
with qa_ghosts.share <= w <= 1 - share (blurred least squares, small rest), the two differ (blurred mean |A - B| >=
qa_ghosts.diff) and the mix covers a box at least 2 * wide_px + 1 wide.

  qa_baked_ghosts.py --district north,southwest      -> out/qa/ghosts/baked_<d>.json (per window: ghost px + ?at=)
  qa_baked_ghosts.py --district all                  every city district (merge order)
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pyvips
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent))
from common import box_sum, load_config, path  # noqa: E402

Image.MAX_IMAGE_PIXELS = None


def blur(a: np.ndarray, r: int) -> np.ndarray:
    return box_sum(a, r, "edge") / (2 * r + 1) ** 2


def mix_map(A: np.ndarray, B: np.ndarray, F: np.ndarray, g: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """Bool ghost map where F = A + w (B - A) with share <= w <= 1 - share, and w (for the window's own weight)."""
    r, s = g["blur_px"], g["share"]
    d = B - A
    num = blur((F - A) * d, r).sum(-1)
    den = blur(d * d, r).sum(-1)
    w = num / np.maximum(den, 1e-3)
    D = blur(np.abs(d).mean(-1), r)
    rest = blur(np.abs(F - A - w[..., None] * d).mean(-1), r)
    m = (D >= g["diff"]) & (w >= s) & (w <= 1 - s) & (rest <= g["baked_rest"] * D)
    k = g["wide_px"]
    m &= box_sum(m, k) >= 0.9 * (2 * k + 1) ** 2
    return m, w


class Ctx:
    """One district's 05b run: windows, tiles, ai_base canvases, the AI mosaic (F) and its frame."""

    def __init__(self, cfg: dict[str, Any], d: str, ai_tif: Path | None = None) -> None:
        am = cfg["ai_map"]
        self.cfg, self.d, self.g, self.n = cfg, d, cfg["qa_ghosts"], am["window_px"]
        self.work = Path(am["workdir"]) / d
        mos = path(cfg, "mosaic")
        meta = json.loads((self.work / "meta.json").read_text("utf-8"))
        ai = json.loads((mos / f"{d}_{am['out_style']}.json").read_text("utf-8"))
        self.ox, self.oy = meta.get("origin_px") or ai["origin_px"]
        self.ok = [self.ox, self.oy] == ai["origin_px"]
        self.F = pyvips.Image.new_from_file(str(ai_tif or mos / f"{d}_{am['out_style']}.tif"))
        self.wins = [w for w in meta["windows"] if not w.get("base") and not w.get("empty")
                     and (self.work / "tiles" / f"{w['id']}.png").exists()]
        self.late = {t for t, v in meta["tiles"].items() if v.get("late")}
        self.bases = []
        bl = cfg["districts"][d].get("ai_base") or []
        for b in ([bl] if isinstance(bl, str) else bl):
            cf = Path(am["workdir"]) / "_basecache" / f"{b}_canvas.npy"
            if cf.exists():
                bo = json.loads((cf.parent / f"{b}_origin.json").read_text("utf-8"))
                bk = np.load(cf.parent / f"{b}_known.npy", mmap_mode="r")
                self.bases.append((b, np.load(cf, mmap_mode="r"), bk, bo[0] - self.ox, bo[1] - self.oy))
            else:
                print(f"{d}: no base cache for {b} (base seams not checked)", flush=True)

    def tile(self, wi: dict[str, Any]) -> np.ndarray:
        return np.asarray(Image.open(self.work / "tiles" / f"{wi['id']}.png").convert("RGB"), np.float32)

    def window(self, wi: dict[str, Any], F: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray, list[tuple[str, np.ndarray, np.ndarray, int]]]:
        """(A, F, [(other, B, ghost map, house px)]) for window wi; house px = ghost px where exactly one of the
        two pictures is tree / lawn green (a house or road seen through trees, or the other way round)."""
        n, x0, y0 = self.n, wi["x0"], wi["y0"]
        x1, y1 = min(x0 + n, self.F.width), min(y0 + n, self.F.height)
        A = self.tile(wi)[:y1 - y0, :x1 - x0]
        if F is None:
            F = np.ndarray((y1 - y0, x1 - x0, 3), np.uint8, self.F.crop(x0, y0, x1 - x0, y1 - y0).write_to_memory()).astype(np.float32)
        others: list[tuple[str, np.ndarray, np.ndarray]] = []
        for b in self.wins:
            if b is wi or abs(b["x0"] - x0) >= n - 32 or abs(b["y0"] - y0) >= n - 32:
                continue
            B = np.zeros_like(A)
            v = np.zeros(A.shape[:2], bool)
            ax0, ay0, ax1, ay1 = max(b["x0"], x0), max(b["y0"], y0), min(b["x0"] + n, x1), min(b["y0"] + n, y1)
            B[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0] = self.tile(b)[ay0 - b["y0"]:ay1 - b["y0"], ax0 - b["x0"]:ax1 - b["x0"]]
            v[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0] = True
            others.append((b["id"], B, v))
        for name, cv, kn, bx, by in self.bases:
            ax0, ay0, ax1, ay1 = max(bx, x0), max(by, y0), min(bx + cv.shape[1], x1), min(by + cv.shape[0], y1)
            if ax0 >= ax1 or ay0 >= ay1:
                continue
            k = np.asarray(kn[ay0 - by:ay1 - by, ax0 - bx:ax1 - bx])
            if not k.any():
                continue
            B = np.zeros_like(A)
            v = np.zeros(A.shape[:2], bool)
            B[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0] = cv[ay0 - by:ay1 - by, ax0 - bx:ax1 - bx]
            v[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0] = k
            others.append((f"base:{name}", B, v))
        ga = green(A, self.cfg)
        out = []
        for name, B, v in others:
            m, _ = mix_map(A, B, F, self.g)
            m &= v
            if m.sum() >= self.g["baked_min_px"]:
                out.append((name, B, m, int((m & (ga != green(B, self.cfg))).sum())))
        return A, F, out


def green(img: np.ndarray, cfg: dict[str, Any]) -> np.ndarray:
    """05b's tree / lawn test (Oklab a), blurred a little (single px of ink do not count)."""
    x = img / 255.0
    lin = np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4).astype(np.float32)
    lms = np.cbrt(lin @ np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
                                  [0.0883024619, 0.2817188376, 0.6299787005]], np.float32).T)
    a = lms @ np.array([1.9779984951, -2.4285922050, 0.4505937099], np.float32)
    return blur((a < cfg["ai_map"]["checks"]["green_a_max"]).astype(np.float32), 2) >= 0.5


def run(cfg: dict[str, Any], d: str, anchor: list[int]) -> list[dict[str, Any]]:
    c = Ctx(cfg, d)
    if not c.ok:
        print(f"{d}: run frame != AI mosaic frame, skipped", flush=True)
        return []

    def one(wi: dict[str, Any]) -> dict[str, Any] | None:
        _, _, out = c.window(wi)
        if not out:
            return None
        gm = np.zeros(out[0][2].shape, bool)
        for _, _, m, _ in out:
            gm |= m
        yy, xx = np.nonzero(gm)
        x0, y0 = wi["x0"], wi["y0"]
        gx, gy = c.ox + x0 + int(np.median(xx)), c.oy + y0 + int(np.median(yy))
        return {"district": d, "window": wi["id"], "late": wi["id"] in c.late, "px": int(gm.sum()),
                "house_px": sum(h for *_, h in out), "with": [(o, int(m.sum()), h) for o, _, m, h in out],
                "box": [int(xx.min()) + x0, int(yy.min()) + y0, int(xx.max()) + x0 + 1, int(yy.max()) + y0 + 1],
                "at": f"{gx - anchor[0]},{gy - anchor[1]},1"}

    with ThreadPoolExecutor(cfg["city"]["workers"]) as ex:
        res = [r for r in ex.map(one, c.wins) if r]
    res.sort(key=lambda r: -r["house_px"])
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--district", required=True, help="name,name or all (city merge order)")
    ap.add_argument("--top", type=int, default=15)
    args = ap.parse_args()
    cfg = load_config()
    ds = cfg["city"]["districts"] if args.district == "all" else args.district.split(",")
    mos = path(cfg, "mosaic")
    anchor = json.loads((mos / f"{cfg['city']['anchor']}_{cfg['ai_map']['out_style']}.json").read_text("utf-8"))["origin_px"]
    od = path(cfg, "qa") / "ghosts"
    od.mkdir(parents=True, exist_ok=True)
    total = 0
    for d in ds:
        if not (Path(cfg["ai_map"]["workdir"]) / d / "meta.json").exists():
            continue
        res = run(cfg, d, anchor)
        (od / f"baked_{d}.json").write_text(json.dumps(res, indent=1), "utf-8")
        total += len(res)
        hot = [r for r in res if r["house_px"] >= cfg["qa_ghosts"]["baked_house_px"]]
        print(f"{d}: {len(res)} windows with baked mixes ({sum(r['px'] for r in res)} px), {len(hot)} with see-through "
              f"houses ({sum(r['house_px'] for r in hot)} px)", flush=True)
        for r in hot[:args.top]:
            print(f"  {r['window']:>8} {'late' if r['late'] else '    '} {r['house_px']:>6} / {r['px']:>6} px  ?at={r['at']}", flush=True)
    print(f"total {total} windows with mixes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
