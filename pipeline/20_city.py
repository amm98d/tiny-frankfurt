"""City mode (#24, DECISIONS T34): merge district mosaics into ONE tile pyramid for the whole city, per district.

Reads out/mosaic/<d>_<style>.tif + .json (origin_px = place in the global image, cover_px = real px for union-cropped
batches, else the whole rectangle). Frame = bbox of every city square (common.city_frame: fixed, so adding a district
never moves a tile). Max level: each tile = sum(w_d * px_d) / sum(w_d) over the districts whose cover meets it, w_d =
x ramp * y ramp, each min(d + 0.5, feather) / feather with d = px to the cover's edge along the row / column (same rule
as 05_stitch inside a district); no district = transparent. Parents = 2x2 means of their children (premultiplied, =
vips dzsave for opaque px). Lossless cache out/city/<name>_<style>/cache/<l>/<x>_<y>.png, published tiles
out/tiles/<name>_<style>/<name>_<style>_files/<l>/<x>_<y>.webp (+ .dzi + .json manifest the viewer config uses).
Incremental: only tiles meeting a new / changed district's cover are made again (+ their parents); others are kept.
Each merge bumps a generation number per district; the viewer loads a tile with ?v=<max gen of the districts that meet it>,
so unchanged tiles keep their URL (cached forever) and changed ones get a new one. Never holds more than a few tiles in RAM.

  20_city.py --district centre            add / update one district (it must have a finished <d>_<style> mosaic)
  20_city.py --district all               every district of config city.districts that has one
  20_city.py --district airport,seam_s    several in one build (their tiles made once)
  20_city.py --district centre --remove   take a district out again
  --name citytest --extra fake            test builds: own output name, extra districts not in config (qa_city_fake.py)
  20_city.py --look sunset --district all  #19: a map look (out/<paths.sunset>/<d>_sunset.tif, 20_sunset.py --mosaic) merged
                                          with the covers, ranks + frame of the live colour city (out/tiles/<name>_sunset, same
                                          tile grid; no UI data); districts the colour city has not merged are skipped
  config city.trim_px                     #24 round 4 (owner: two thin strips stick out at the map edge): map px rects cut
                                          out of a district's cover. A change of only these re-makes only the tiles near
                                          the cuts; --trim-only does that even when the mosaic changed since its merge
                                          (keeps the merged picture + its signature elsewhere: another job's mosaic in work)
"""
from __future__ import annotations

import json
import math
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pyvips

from common import Rect, base_args, box_sum, city_frame, load_config, merge_rects, path

BIG = 1 << 30


def find_meta(cfg: dict[str, Any], d: str, style: str) -> tuple[Path, dict[str, Any]] | None:
    tif = path(cfg, "mosaic") / f"{d}_{style}.tif"
    js = tif.with_suffix(".json")
    if not (tif.exists() and js.exists()):
        return None
    meta = json.loads(js.read_text("utf-8"))
    if not meta.get("cover_px"):   # union crop: cover_px is written by 05_stitch; later steps (05b, 05c, 17) keep the crop
        for p in sorted(path(cfg, "mosaic").glob(f"{d}_*.json")):
            m = json.loads(p.read_text("utf-8"))
            if isinstance(m, dict) and m.get("cover_px") and m.get("origin_px") == meta["origin_px"] \
                    and m.get("size_px") == meta["size_px"]:
                meta["cover_px"] = m["cover_px"]
                break
    return tif, meta


def cover_of(meta: dict[str, Any]) -> list[Rect]:
    ox, oy = meta["origin_px"]
    if meta.get("cover_px"):
        return [(ox + a, oy + b, ox + c, oy + e) for a, b, c, e in meta["cover_px"]]
    w, h = meta["size_px"]
    return [(ox, oy, ox + w, oy + h)]


def fill_cover(own: list[Rect], others: list[Rect], grow: int, k: int = 8) -> list[Rect]:
    """#24 city_fill district (T42): its own cover minus every other district's cover, grown by grow px (feather into
    them), clipped to its own cover; on a k px grid, as row-band rects."""
    x0, y0 = min(r[0] for r in own) // k * k, min(r[1] for r in own) // k * k
    x1, y1 = max(r[2] for r in own), max(r[3] for r in own)
    w, h = -(-(x1 - x0) // k), -(-(y1 - y0) // k)

    def raster(rects: list[Rect]) -> np.ndarray:
        m = np.zeros((h, w), bool)
        for a, b, c, e in rects:
            m[max(0, (b - y0) // k):max(0, -(-(e - y0) // k)), max(0, (a - x0) // k):max(0, -(-(c - x0) // k))] = True
        return m
    mine = raster(own)
    hole = mine & ~raster(others)
    g = -(-grow // k)   # grow = box dilation by g cells (separable max via cumulative sums)
    c = np.pad(hole.astype(np.int32), ((g + 1, g), (g + 1, g))).cumsum(0).cumsum(1)
    n = c[2 * g + 1:, 2 * g + 1:] - c[:-2 * g - 1, 2 * g + 1:] - c[2 * g + 1:, :-2 * g - 1] + c[:-2 * g - 1, :-2 * g - 1]
    keep = (n > 0) & mine
    out: list[Rect] = []
    for y in range(h):
        row = np.flatnonzero(np.diff(np.concatenate([[0], keep[y].astype(np.int8), [0]])))
        out += [(int(x0 + a * k), y0 + y * k, int(x0 + b * k), y0 + (y + 1) * k) for a, b in zip(row[0::2], row[1::2])]
    return merge_rects(out) if out else []


def trim_cover(cover: list[Rect], cuts: list[Rect]) -> list[Rect]:
    """Cover minus the cut rects (#24 city.trim_px), as row-band rects."""
    out = list(cover)
    for t in cuts:
        nxt: list[Rect] = []
        for r in out:
            if not (r[0] < t[2] and t[0] < r[2] and r[1] < t[3] and t[1] < r[3]):
                nxt.append(r)
                continue
            y0, y1 = max(r[1], t[1]), min(r[3], t[3])
            nxt += [q for q in ((r[0], r[1], r[2], t[1]), (r[0], t[3], r[2], r[3]), (r[0], y0, t[0], y1), (t[2], y0, r[2], y1))
                    if q[0] < q[2] and q[1] < q[3]]
        out = nxt
    return merge_rects(out) if out else []


def meets(r: Rect, rects: list[Rect]) -> bool:
    return any(r[0] < q[2] and q[0] < r[2] and r[1] < q[3] and q[1] < r[3] for q in rects)


def ramp_1d(mask: np.ndarray, feather: int) -> np.ndarray:
    """Per row of a 0/1 mask: weight min(d + 0.5, F) / F, d = px to the nearest 0 in that row minus 1 (edge px = 0)."""
    n = mask.shape[1]
    idx = np.arange(n, dtype=np.int32)[None, :]
    zl = np.where(mask == 0, idx, -BIG)
    np.maximum.accumulate(zl, axis=1, out=zl)
    zr = np.where(mask == 0, idx, BIG)[:, ::-1]
    np.minimum.accumulate(zr, axis=1, out=zr)
    zr = zr[:, ::-1]
    d = np.minimum(idx - zl, zr - idx).astype(np.float32) - 0.5   # = (px to the edge) + 0.5
    return np.clip(d, 0, feather) / feather


def weight(cover: list[Rect], box: Rect, feather: int) -> np.ndarray | float:
    """Feather weight of one district over a tile box (global px); 1.0 when the box is deep inside one cover rect."""
    x0, y0, x1, y1 = box
    F = feather
    if any(q[0] <= x0 - F and q[1] <= y0 - F and q[2] >= x1 + F and q[3] >= y1 + F for q in cover):
        return 1.0

    def mask(ax0: int, ay0: int, ax1: int, ay1: int) -> np.ndarray:
        m = np.zeros((ay1 - ay0, ax1 - ax0), np.uint8)
        for q in cover:
            a, b, c, e = max(q[0], ax0), max(q[1], ay0), min(q[2], ax1), min(q[3], ay1)
            if a < c and b < e:
                m[b - ay0:e - ay0, a - ax0:c - ax0] = 1
        return m

    # outside the wide box counts as covered (only distances up to F matter): pad with a 1 border
    pad = ((0, 0), (1, 1))
    wx = ramp_1d(np.pad(mask(x0 - F, y0, x1 + F, y1), pad, constant_values=1), F)[:, F + 1:F + 1 + x1 - x0]
    wy = ramp_1d(np.pad(mask(x0, y0 - F, x1, y1 + F).T, pad, constant_values=1), F)[:, F + 1:F + 1 + y1 - y0].T
    m = mask(x0, y0, x1, y1)
    return wx * wy * m


class City:
    def __init__(self, cfg: dict[str, Any], name: str, style: str):
        self.cfg, self.c = cfg, cfg["city"]
        self.name, self.style = name, style
        self.key = f"{name}_{style}"
        self.root = path(cfg, "mosaic").parent / "city" / self.key
        self.cache = self.root / "cache"
        self.out = path(cfg, "tiles") / self.key
        self.files = self.out / f"{self.key}_files"
        self.T, self.F = self.c["tile_size"], self.c["feather_px"]
        sp = self.root / "state.json"
        self.state: dict[str, Any] = json.loads(sp.read_text("utf-8")) if sp.exists() else {"districts": {}, "gen": 0}
        self.imgs: dict[str, pyvips.Image] = {}
        self.src: dict[str, str] = {}   # --trim-src: read these files instead (the merged picture of a mosaic in work)

    def frame(self, anchor_meta: dict[str, Any]) -> None:
        fr = list(city_frame(self.cfg, tuple(anchor_meta["origin_px"])))
        if self.state.get("frame") not in (None, fr) or self.state.get("tile") not in (None, self.T):
            raise SystemExit(f"city frame / tile size changed ({self.state.get('frame')} -> {fr}): run with --force --district all "
                             f"after deleting {self.root} and {self.out}")
        self.state["frame"], self.state["tile"] = fr, self.T
        self.state["anchor"] = {"name": self.c["anchor"], "origin": anchor_meta["origin_px"]}
        self.fx, self.fy, self.W, self.H = fr
        self.L = math.ceil(math.log2(max(self.W, self.H)))

    def lsize(self, l: int) -> tuple[int, int]:
        f = 2 ** (self.L - l)
        return math.ceil(self.W / f), math.ceil(self.H / f)

    def tbox(self, l: int, x: int, y: int) -> tuple[int, int, int, int]:   # level px box
        lw, lh = self.lsize(l)
        return x * self.T, y * self.T, min(lw, (x + 1) * self.T), min(lh, (y + 1) * self.T)

    def tiles_meeting(self, rects: list[Rect]) -> set[tuple[int, int]]:
        T, out = self.T, set()
        for a, b, c, e in rects:
            a, b, c, e = a - self.fx, b - self.fy, c - self.fx, e - self.fy
            for y in range(max(0, b // T), (min(e, self.H) - 1) // T + 1):
                for x in range(max(0, a // T), (min(c, self.W) - 1) // T + 1):
                    out.add((x, y))
        return out

    def img(self, d: str) -> pyvips.Image:
        if d not in self.imgs:
            im = pyvips.Image.new_from_file(self.src.get(d) or self.state["districts"][d]["tif"], access="random")
            self.imgs[d] = (im.flatten() if im.hasalpha() else im)[0:3]
        return self.imgs[d]

    # ---- tiles ----
    def cpath(self, l: int, x: int, y: int) -> Path:
        return self.cache / str(l) / f"{x}_{y}.png"

    def wpath(self, l: int, x: int, y: int) -> Path:
        return self.files / str(l) / f"{x}_{y}.{self.cfg['tiles']['format']}"

    def save(self, l: int, x: int, y: int, a: np.ndarray | None) -> int:
        """Write cache PNG + public tile; None / fully transparent = delete both. Returns 1 if a tile exists."""
        cp, wp = self.cpath(l, x, y), self.wpath(l, x, y)
        if a is None or not a[..., 3].any():
            cp.unlink(missing_ok=True)
            wp.unlink(missing_ok=True)
            return 0
        cp.parent.mkdir(parents=True, exist_ok=True)
        wp.parent.mkdir(parents=True, exist_ok=True)
        cp.unlink(missing_ok=True)   # a preview cache may be hard-linked to the real one: never write through the link
        opaque = bool((a[..., 3] == 255).all())
        arr = np.ascontiguousarray(a[..., :3] if opaque else a)
        im = pyvips.Image.new_from_memory(arr.tobytes(), arr.shape[1], arr.shape[0], arr.shape[2], "uchar") \
            .copy(interpretation="srgb")
        im.pngsave(str(cp), compression=self.c["cache_png_level"])
        t = self.cfg["tiles"]
        tmp = wp.with_name(wp.stem + ".tmp" + wp.suffix)
        im.webpsave(str(tmp), Q=t["quality"])
        tmp.replace(wp)
        return 1

    def load(self, l: int, x: int, y: int) -> np.ndarray | None:
        p = self.cpath(l, x, y)
        if not p.exists():
            return None
        im = pyvips.Image.new_from_file(str(p))
        a = np.ndarray((im.height, im.width, im.bands), np.uint8, im.write_to_memory())
        if im.bands == 3:
            a = np.dstack([a, np.full(a.shape[:2], 255, np.uint8)])
        return a

    def make_top(self, x: int, y: int) -> int:
        """Max-level tile from the district mosaics (feathered where districts overlap)."""
        bx0, by0, bx1, by1 = self.tbox(self.L, x, y)
        box = (bx0 + self.fx, by0 + self.fy, bx1 + self.fx, by1 + self.fy)
        cut = self.c.get("ghost_cut") or {}
        m = cut.get("blur_px", 0) if self.c.get("priority") else 0   # margin: the ghost cut's blur sees across tile edges
        acc, wsum = self.compose((box[0] - m, box[1] - m, box[2] + m, box[3] + m))
        if m:
            acc, wsum = acc[m:-m, m:-m], wsum[m:-m, m:-m]
        on = wsum > 0
        out = np.zeros((*wsum.shape, 4), np.uint8)
        out[..., :3] = np.clip(acc / np.where(on, wsum, 1)[..., None] + 0.5, 0, 255).astype(np.uint8)
        out[..., 3] = on * 255
        return self.save(self.L, x, y, out if on.any() else None)

    def compose(self, box: Rect) -> tuple[np.ndarray, np.ndarray]:
        """Weighted sum of every district's px over a global px box + the weight sum."""
        w, h = box[2] - box[0], box[3] - box[1]
        acc = np.zeros((h, w, 3), np.float32)
        wsum = np.zeros((h, w), np.float32)
        prio = self.c.get("priority", False)   # #24 round 4: earlier districts win (no 50/50 double pictures in deep overlaps)
        cut = self.c.get("ghost_cut") if prio else None
        for d in self.order():
            st = self.state["districts"][d]
            cover = [tuple(r) for r in st["cover"]]
            if not meets(box, cover):
                continue
            wt = weight(cover, box, self.F)
            ox, oy = st["origin"]
            im = self.img(d)
            # mosaic px of the box, clipped to the mosaic; the rest stays 0 (and has weight 0: outside the cover)
            a0, b0 = max(box[0] - ox, 0), max(box[1] - oy, 0)
            a1, b1 = min(box[2] - ox, im.width), min(box[3] - oy, im.height)
            if a0 >= a1 or b0 >= b1:
                continue
            reg = im.crop(a0, b0, a1 - a0, b1 - b0)
            px = np.ndarray((b1 - b0, a1 - a0, 3), np.uint8, reg.write_to_memory()).astype(np.float32)
            sl = (slice(b0 + oy - box[1], b1 + oy - box[1]), slice(a0 + ox - box[0], a1 + ox - box[0]))
            if prio:   # this district only fills what the earlier ones leave (their feather ramps): w * (1 - sum so far)
                wd = np.full((b1 - b0, a1 - a0), wt, np.float32) if isinstance(wt, float) else wt[sl]
                g = self.ghost_cut(cut, acc[sl], wsum[sl], px, wd) if cut else 1.0
                ws = wd * np.clip(1 - wsum[sl], 0, 1) * g
                acc[sl] += px * ws[..., None]
                wsum[sl] += ws
            elif isinstance(wt, float):
                acc[sl] += px
                wsum[sl] += 1.0
            else:
                ws = wt[sl]
                acc[sl] += px * ws[..., None]
                wsum[sl] += ws
        return acc, wsum

    def ghost_cut(self, cut: dict[str, Any], acc: np.ndarray, wsum: np.ndarray, px: np.ndarray, wd: np.ndarray) -> np.ndarray | float:
        """#24 round 4 (owner: see-through airport buildings): in the feather ramp of the earlier districts (0 < wsum < 1)
        a later district that drew something else (blurred mean |RGB diff| from diff_lo to diff_hi) no longer cross-fades
        over feather_px: the earlier ones' weight goes to a steep step at wsum = at (width_px wide). Two pictures that
        agree keep the long feather. In place on acc / wsum (views of the tile arrays); returns the factor on the later
        district's own weight (cut.cross)."""
        part = (wsum > 0) & (wsum < 1) & (wd > 0)
        if not part.any():
            return 1.0
        prev = acc / np.maximum(wsum, 1e-6)[..., None]
        r = cut["blur_px"]
        dif = np.abs(px - prev).mean(-1) * part
        n = box_sum(part, r)
        dif = box_sum(dif, r) / np.maximum(n, 1)
        k = np.clip((dif - cut["diff_lo"]) / (cut["diff_hi"] - cut["diff_lo"]), 0, 1) * part
        if cut.get("cross"):
            # #24 (owner 2026-12-12, ghosts again): the earlier ones win where their weight is >= min(at, cross * wd) (where the
            # later district fades out itself, e.g. narrow overlaps / fill corners, that is near where the two ramps cross:
            # inside both covers, never a line on the later one's own edge; cross < 1: a tie, e.g. two covers that end at the
            # same map edge, goes to the earlier one). The loser's weight goes to 0, the winner's stays as it is (lifting it to
            # 1 would also shut out a third district that lies deeper there: straight lines). The step is relative (wsum / t):
            # as steep as the plain one at t = at, and still steep where both weights are tiny (near a shared edge)
            t = np.maximum(np.minimum(cut["at"], cut["cross"] * wd), 1e-6)
            win = np.clip((wsum / t - 1) * (cut["at"] * self.F / cut["width_px"]) + 0.5, 0, 1)
            f = 1 - k * (1 - win)
            acc *= f[..., None]
            wsum *= f
            return 1 - k * win
        # the 2026-12-10 merge (qa_ghosts --live): the earlier ones' weight steps to 0 / 1 at wsum = at
        steep = np.clip((wsum - cut["at"]) * (self.F / cut["width_px"]) + 0.5, 0, 1)
        a2 = wsum + (steep - wsum) * k
        acc *= np.where(wsum > 0, a2 / np.maximum(wsum, 1e-6), 0)[..., None]
        wsum[...] = a2
        return 1.0

    def make_parent(self, l: int, x: int, y: int) -> int:
        """2x2 mean of the four children (alpha-weighted; opaque = (a + b + c + d + 2) // 4 like vips dzsave; alpha = max)."""
        T = self.T
        cw, ch = self.lsize(l + 1)
        x0, y0 = 2 * x * T, 2 * y * T
        w2, h2 = min(cw, x0 + 2 * T) - x0, min(ch, y0 + 2 * T) - y0
        big = np.zeros((h2 + (h2 & 1), w2 + (w2 & 1), 4), np.uint8)
        anyc = False
        for dy in (0, 1):
            for dx in (0, 1):
                c = self.load(l + 1, 2 * x + dx, 2 * y + dy)
                if c is None:
                    continue
                anyc = True
                big[dy * T:dy * T + c.shape[0], dx * T:dx * T + c.shape[1]] = c
        if not anyc:
            return self.save(l, x, y, None)
        if w2 & 1:   # odd level edge: repeat the last column / row
            big[:, w2] = big[:, w2 - 1]
        if h2 & 1:
            big[h2] = big[h2 - 1]
        b = big.astype(np.uint32)
        a = b[..., 3]
        asum = a[0::2, 0::2] + a[1::2, 0::2] + a[0::2, 1::2] + a[1::2, 1::2]
        out = np.zeros((b.shape[0] // 2, b.shape[1] // 2, 4), np.uint8)
        full = asum == 4 * 255
        for ch_ in range(3):
            v = b[..., ch_]
            s_plain = v[0::2, 0::2] + v[1::2, 0::2] + v[0::2, 1::2] + v[1::2, 1::2]
            va = v * a
            s_pre = va[0::2, 0::2] + va[1::2, 0::2] + va[0::2, 1::2] + va[1::2, 1::2]
            mixed = np.where(asum > 0, (s_pre + asum // 2) // np.maximum(asum, 1), 0)
            out[..., ch_] = np.where(full, (s_plain + 2) // 4, mixed)
        # alpha = max of the four (an odd level edge or a cover edge never turns into a see-through line)
        out[..., 3] = np.maximum(np.maximum(a[0::2, 0::2], a[1::2, 0::2]), np.maximum(a[0::2, 1::2], a[1::2, 1::2]))
        return self.save(l, x, y, out)

    def overlap_tiles(self) -> set[tuple[int, int]]:
        """Max-level tiles where >= 2 districts have px and the first one does not cover the whole tile at weight 1: the
        only tiles the overlap settings (priority, ghost_cut) change."""
        ds, T, F = self.state["districts"], self.T, self.F
        covers = {d: [tuple(r) for r in ds[d]["cover"]] for d in self.order()}
        out = set()
        for x, y in self.tiles_meeting([r for cv in covers.values() for r in cv]):
            box = (x * T + self.fx, y * T + self.fy, (x + 1) * T + self.fx, (y + 1) * T + self.fy)
            hit = [d for d, cv in covers.items() if meets(box, cv)]
            if len(hit) < 2 or any(q[0] <= box[0] - F and q[1] <= box[1] - F and q[2] >= box[2] + F and q[3] >= box[3] + F
                                   for q in covers[hit[0]]):
                continue
            out.add((x, y))
        return out

    def order(self) -> list[str]:
        ds = self.state["districts"]
        return sorted(ds, key=lambda d: ds[d]["rank"])

    def build(self, dirty: list[Rect]) -> dict[str, int]:
        todo = self.tiles_meeting(dirty)
        counts: dict[str, int] = {}
        with ThreadPoolExecutor(self.c["workers"]) as ex:
            for l in range(self.L, -1, -1):
                t0 = time.time()
                fn = self.make_top if l == self.L else (lambda x, y, l=l: self.make_parent(l, x, y))
                n = sum(ex.map(lambda k: fn(*k), sorted(todo)))
                counts[str(l)] = len(todo)
                print(f"  level {l}: {len(todo)} tiles made, {n} with px ({time.time() - t0:.1f} s)", flush=True)
                todo = {(x // 2, y // 2) for x, y in todo}
        return counts

    def write(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "state.json").write_text(json.dumps(self.state, indent=1), "utf-8")
        self.out.mkdir(parents=True, exist_ok=True)
        t = self.cfg["tiles"]
        (self.out / f"{self.key}.dzi").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n<Image xmlns="http://schemas.microsoft.com/deepzoom/2008"\n'
            f'  Format="{t["format"]}"\n  Overlap="0"\n  TileSize="{self.T}"\n  >\n  <Size \n    Height="{self.H}"\n'
            f'    Width="{self.W}"\n  />\n</Image>\n', "utf-8")
        man = self.manifest()
        (self.out / f"{self.key}.json").write_text(json.dumps(man, indent=1), "utf-8")
        if self.style == self.c["style"]:   # #19 a look (sunset) has no UI data of its own
            self.ui(man)

    def manifest(self) -> dict[str, Any]:
        """Map px (= global px - anchor origin) for the viewer: frame, content box, districts (cover, offset, gen)."""
        t = self.cfg["tiles"]
        ax, ay = self.state["anchor"]["origin"]
        cov = [r for st in self.state["districts"].values() for r in st["cover"]]
        box = [min(r[0] for r in cov) - ax, min(r[1] for r in cov) - ay, max(r[2] for r in cov) - ax, max(r[3] for r in cov) - ay]             if cov else [0, 0, 1, 1]
        return {"name": self.name, "style": self.style, "anchor": self.state["anchor"]["name"], "box": box,
               "frame": self.state["frame"], "tile": self.T, "fmt": t["format"], "levels": self.L + 1,
               "districts": [{"name": d, "gen": st["gen"], "squares": st["squares"],
                              "origin": [st["origin"][0] - ax, st["origin"][1] - ay], "size": st["size"],
                              "cover": [[a - ax, b - ay, c - ax, e - ay] for a, b, c, e in st["cover"]]}
                             for d in self.order() for st in [self.state["districts"][d]]]}

    # ---- city UI data (labels, lines, progress of every merged district) -> out/tiles/<name>_ui/ ----
    def ui(self, man: dict[str, Any]) -> None:
        tiles, c = path(self.cfg, "tiles"), self.c
        out = tiles / f"{self.name}_ui"
        out.mkdir(parents=True, exist_ok=True)
        ds = {d["name"]: d for d in man["districts"]}
        bx, by = man["box"][0], man["box"][1]

        def load(d: str, f: str) -> dict[str, Any] | None:
            p = tiles / f"{d}_ui" / f
            return json.loads(p.read_text("utf-8")) if p.exists() else None

        def put(f: str, data: dict[str, Any]) -> None:
            txt = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            p = out / f
            if not p.exists() or p.read_text("utf-8") != txt:
                p.unlink(missing_ok=True)   # may be hard-linked into a built site: never write through the link
                p.write_text(txt, "utf-8")
        # labels: map px; one label per name within dedupe_px (districts overlap). City quarters (k "d"): each area labels
        # only the part of a quarter it shows, so neighbours give the same quarter twice far apart -> one per name,
        # at the mean of those points (= middle of the quarter's visible ground across the areas)
        poi: dict[str, Any] | None = None
        quarters: dict[str, list[dict[str, Any]]] = {}
        for d in self.order():
            src = load(d, "poi.json")
            if not src:
                continue
            ox, oy = ds[d]["origin"]
            if poi is None:
                poi = {**src, "labels": [], "district": self.name}
            for lb in src["labels"]:
                x, y = lb["x"] + ox, lb["y"] + oy
                if lb.get("k") == "d":
                    quarters.setdefault(lb["n"], []).append({**lb, "x": x, "y": y})
                    continue
                if any(o["n"] == lb["n"] and abs(o["x"] - x) + abs(o["y"] - y) < c["dedupe_px"] for o in poi["labels"]):
                    continue
                poi["labels"].append({**lb, "x": round(x, 1), "y": round(y, 1)})
        # a quarter that is one Stadtteil of the districts layer (22_districts, same map px): its label point there. The mean
        # of the areas' points only covers what each area showed (Höchst sat 3,500 px off); merged names (Nordend =
        # Nordend West + Ost) sit at the mean of their Stadtteile's points (Reddit 2026-12-22: the mean of the areas' points put
        # "Sachsenhausen" 2 km south, near the Stadtwald); a name in no Stadtteil keeps the areas' mean
        dj = tiles / f"{self.name}_districts" / "districts.json"
        centre = {d["n"]: d["c"] for d in json.loads(dj.read_text("utf-8"))["districts"]} if dj.exists() else {}
        dn = self.cfg["poi"]["district_names"]
        for shown in set(dn.values()):
            if shown and shown not in centre and (parts := [centre[k] for k, v in dn.items() if v == shown and k in centre]):
                centre[shown] = [round(sum(p[0] for p in parts) / len(parts)), round(sum(p[1] for p in parts) / len(parts))]
        for name, qs in quarters.items():
            assert poi is not None
            pt = centre.get(name)
            poi["labels"].append({**qs[0], "x": float(pt[0]) if pt else round(sum(q["x"] for q in qs) / len(qs), 1),
                                  "y": float(pt[1]) if pt else round(sum(q["y"] for q in qs) / len(qs), 1)})
        if poi:
            poi["size"] = [man["box"][2], man["box"][3]]
            put("poi.json", poi)
        # transit lines: content-box px (lines.js grids start at 0; the viewer draws them on a sub-map at the box's top left)
        lines: dict[str, Any] | None = None
        by_ref: dict[str, dict[str, Any]] = {}
        for d in self.order():
            src = load(d, "lines.json")
            if not src:
                continue
            dx, dy = ds[d]["origin"][0] - bx, ds[d]["origin"][1] - by
            if lines is None:
                lines = {**src, "lines": [], "stations": [], "groups": [], "district": self.name}
            g0 = len(lines["groups"])
            lines["groups"] += src.get("groups", [])
            for l in src["lines"]:
                ch = [{**k, "p": [round(v + (dx if i % 2 == 0 else dy), 1) for i, v in enumerate(k["p"])],
                       **({"g": [g + g0 for g in k["g"]]} if "g" in k else {})} for k in l["chains"]]
                if l["ref"] in by_ref:
                    by_ref[l["ref"]]["chains"] += ch
                else:
                    by_ref[l["ref"]] = {**l, "chains": ch}
                    lines["lines"].append(by_ref[l["ref"]])
            for st in src["stations"]:
                x, y = st["x"] + dx, st["y"] + dy
                o = next((o for o in lines["stations"] if o["n"] == st["n"] and abs(o["x"] - x) + abs(o["y"] - y) < c["dedupe_px"]), None)
                if o:
                    o["l"] = sorted(set(o["l"]) | set(st["l"]))
                else:
                    lines["stations"].append({**st, "x": round(x, 1), "y": round(y, 1)})
        if lines:
            lines["size"] = [man["box"][2] - bx, man["box"][3] - by]
            put("lines.json", lines)
        # progress: done = squares of every merged district, in the anchor's px (= map px)
        prog = __import__("importlib").import_module("11_progress")
        done = {s for d in man["districts"] for s in d["squares"]}
        prog.write_progress(self.cfg, self.state["anchor"]["name"], done, out / "progress.json")


def look_main(cfg: dict[str, Any], args: Any) -> int:
    """#19 a map look of the city (sunset): one <d>_<look>.tif per district (same crop as its colour mosaic), merged with
    the colour city's covers + ranks (T42 fill covers included), so its tiles are the colour tiles' twins (same grid,
    same blend). Incremental like the colour city: a district is redone when its look mosaic or its cover changed."""
    c, look = cfg["city"], args.look
    base = City(cfg, args.name or c["name"], c["style"])
    if not base.state.get("frame"):
        print(f"no colour city {base.key} (state.json) yet: run 20_city.py first")
        return 1
    city = City(cfg, args.name or c["name"], look)
    found = find_meta(cfg, c["anchor"], c["style"])
    if not found:
        print(f"anchor {c['anchor']} has no {c['style']} mosaic")
        return 1
    city.frame(found[1])
    if city.state["frame"] != base.state["frame"]:
        raise SystemExit(f"{city.key}: frame differs from {base.key}")
    bs, ds = base.state["districts"], city.state["districts"]
    want = list(bs) if args.district == "all" else [args.district]
    dirty: list[Rect] = []
    for d in [d for d in list(ds) if d not in bs]:   # gone from the colour city
        if args.district in ("all", d):
            dirty += [tuple(r) for r in ds.pop(d)["cover"]]
            print(f"{d}: removed (not in {base.key})")
    for d in want:
        if d not in bs:
            print(f"{d}: not in {base.key}, skipped")
            continue
        b = bs[d]
        if args.remove:
            if d in ds:
                dirty += [tuple(r) for r in ds.pop(d)["cover"]]
                print(f"{d}: removed")
            continue
        tif = path(cfg, look) / f"{d}_{look}.tif"
        js = tif.with_suffix(".json")
        if not (tif.exists() and js.exists()):
            print(f"{d}: no {look} mosaic ({tif}) yet, skipped")
            continue
        meta = json.loads(js.read_text("utf-8"))
        cover = b["cover"]
        if meta["origin_px"] != b["origin"] or meta["size_px"] != b["size"]:   # the colour city still has an older crop
            (ox, oy), (w, h) = meta["origin_px"], meta["size_px"]
            own = [[ox + a, oy + b2, ox + c2, oy + e] for a, b2, c2, e in meta.get("cover_px") or [[0, 0, w, h]]]   # its real px
            cover = [[max(r[0], q[0]), max(r[1], q[1]), min(r[2], q[2]), min(r[3], q[3])] for r in cover for q in own]
            cover = [r for r in cover if r[0] < r[2] and r[1] < r[3]]
            print(f"{d}: {look} crop {meta['origin_px']} {meta['size_px']} != colour {b['origin']} {b['size']} (colour city not re-merged yet): cover clipped")
        sig = [tif.stat().st_size, tif.stat().st_mtime_ns, json.dumps(cover), c["feather_px"], cfg["tiles"]["quality"], b["rank"]]
        old = ds.get(d)
        if old and old["sig"] == sig and not args.force:
            print(f"{d}: up to date")
            continue
        if old:
            dirty += [tuple(r) for r in old["cover"]]
        dirty += [tuple(r) for r in cover]
        city.state["gen"] += 1
        ds[d] = {"tif": str(tif), "sig": sig, "origin": meta["origin_px"], "size": meta["size_px"], "cover": cover,
                 "squares": b["squares"], "gen": city.state["gen"], "rank": b["rank"]}
        print(f"{d}: {look}, cover of {base.key} ({len(cover)} rects), gen {city.state['gen']}")
    if not dirty:
        city.write()
        print("nothing to do")
        return 0
    t0 = time.time()
    print(f"{city.key}: frame {city.W}x{city.H} px, {city.L + 1} levels, {city.T} px tiles")
    city.build(dirty)
    city.write()
    n = sum(1 for _ in city.files.rglob(f"*.{cfg['tiles']['format']}"))
    mb = sum(p.stat().st_size for p in city.files.rglob("*.*")) / 2**20
    print(f"{city.key}: {n} tiles, {mb:.0f} MiB, districts {', '.join(city.order())} ({time.time() - t0:.0f} s)")
    missing = [d for d in bs if d not in ds]
    if missing:
        print(f"  not in {city.key} yet (their tiles fall back to plain colour in the viewer): {', '.join(missing)}")
    return 0


def qc_ok(cfg: dict[str, Any], d: str, tif: Path, override: bool) -> bool:
    """#24 QC gate (owner 2026-11-20): a district goes into the city only after pipeline/23_qc.py checked this exact
    mosaic and every spot is fixed (05g_repair) or accepted (config qc.accept); --qc-ok merges with open spots."""
    if d in (cfg["qc"].get("skip") or []) or d == cfg["city"]["anchor"]:
        return True
    fj = path(cfg, "qa") / "qc" / d / "faults.json"
    if not fj.exists() or fj.stat().st_mtime < tif.stat().st_mtime:
        print(f"{d}: QC gate: run pipeline/23_qc.py --district {d} on the current mosaic first (no / older report)")
        return False
    open_ = [f for f in json.loads(fj.read_text("utf-8")) if not f.get("accepted")]
    if open_ and not override:
        print(f"{d}: QC gate: {len(open_)} open spots ({fj.parent / 'report.html'}): fix (05g_repair) or accept (qc.accept), "
              f"or merge anyway with --qc-ok")
        return False
    if open_:
        print(f"{d}: QC gate overridden with {len(open_)} open spots")
    return True


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--style", help="merged style (default city.style)")
    ap.add_argument("--name", help="output name (default city.name); test builds use their own")
    ap.add_argument("--extra", default="", help="comma list of extra districts not in config (mosaic JSON must hold squares)")
    ap.add_argument("--remove", action="store_true", help="take --district out of the city")
    ap.add_argument("--qc-ok", action="store_true", help="#24 QC gate override: merge although 23_qc lists open spots "
                    "(say so in the commit / TASKS note); a missing or stale QC report still blocks")
    ap.add_argument("--trim-only", action="store_true", help="#24: apply a city.trim_px change only (tiles near the cuts), "
                    "even if the mosaic changed since its merge (that change waits for a normal merge)")
    ap.add_argument("--trim-src", default="", help="with --trim-only: d=file,... the picture that is merged now (e.g. "
                    "out/mosaic/airport_AIC3roads5_prerunway.tif), so the re-made tiles near the cuts match the rest")
    ap.add_argument("--overlaps", action="store_true", help="#24: city.ghost_cut changed: re-make only the tiles where "
                    "districts overlap (+ their parents) and update every district's signature; other tiles stay as they are")
    ap.add_argument("--look", help="#19: merge out/<paths.LOOK>/<d>_LOOK.tif with the colour city's covers (e.g. sunset)")
    args = ap.parse_args()
    if not args.district:
        print("20_city needs --district <name> | all")
        return 1
    cfg = load_config()
    c = cfg["city"]
    if args.look:
        return look_main(cfg, args)
    style = args.style or c["style"]
    city = City(cfg, args.name or c["name"], style)
    extra = [e for e in args.extra.split(",") if e]
    names = [*c["districts"], *extra]
    found = find_meta(cfg, c["anchor"], style)
    if not found:
        print(f"anchor {c['anchor']} has no {style} mosaic")
        return 1
    city.frame(found[1])
    if args.trim_src and not args.trim_only:
        print("--trim-src needs --trim-only")
        return 1
    for kv in filter(None, args.trim_src.split(",")):
        k, v = kv.split("=", 1)
        if not Path(v).exists():
            print(f"--trim-src {k}: {v} not found")
            return 1
        city.src[k] = v
    want = names if args.district == "all" else args.district.split(",")   # a,b,c: one build for several
    ds = city.state["districts"]
    if args.overlaps:
        if args.district != "all":
            print("--overlaps needs --district all")
            return 1
        gc = [json.dumps(c["ghost_cut"], sort_keys=True)] if c.get("priority") and c.get("ghost_cut") else []
        for d, st in ds.items():   # sig = [size, mtime, cover, feather, (1 = priority), (ghost_cut json), quality, ...]
            rest = st["sig"][4:]
            rest = rest[1:] if rest[:1] == [1] else rest
            rest = rest[1:] if rest and str(rest[0]).startswith("{") else rest
            st["sig"] = [*st["sig"][:4], *([1] if c.get("priority") else []), *gc, *rest]
        T = city.T
        tiles = city.overlap_tiles()
        print(f"{city.key}: {len(tiles)} overlap tiles to re-make")
        city.build([(x * T + city.fx, y * T + city.fy, (x + 1) * T + city.fx, (y + 1) * T + city.fy) for x, y in tiles])
        city.write()
        return 0
    dirty: list[Rect] = []
    ax, ay = found[1]["origin_px"]
    grow = c["feather_px"] + ((c.get("ghost_cut") or {}).get("blur_px", 0) if c.get("priority") else 0)
    plain = lambda s: [v for v in s if not (isinstance(v, list) and v[:1] == ["trim"]) and not str(v).startswith("fill:")]  # noqa: E731
    for d in want:
        if d not in names:
            print(f"{d}: not in city.districts (or --extra)")
            return 1
        if args.remove:
            if d in ds:
                dirty += [tuple(r) for r in ds.pop(d)["cover"]]
                print(f"{d}: removed")
            continue
        fm = find_meta(cfg, d, style)
        if not fm:
            if args.district != "all":
                print(f"{d}: no {style} mosaic (out/mosaic/{d}_{style}.tif) yet")
                return 1
            continue
        tif, meta = fm
        sig = [tif.stat().st_size, tif.stat().st_mtime_ns, json.dumps(meta.get("cover_px")), c["feather_px"], *([1] if c.get("priority") else []),
               *([json.dumps(c["ghost_cut"], sort_keys=True)] if c.get("priority") and c.get("ghost_cut") else []),
               cfg["tiles"]["quality"]]
        cuts = [(a + ax, b + ay, cc + ax, e + ay) for a, b, cc, e in (c.get("trim_px") or {}).get(d) or []]
        if cuts:
            sig.append(["trim", [list(t) for t in cuts]])
        old = ds.get(d)
        if old and old["sig"] == sig and not args.force:
            print(f"{d}: up to date")
            continue
        old_cuts = [tuple(t) for v in (old or {}).get("sig", []) if isinstance(v, list) and v[:1] == ["trim"] for t in v[1]]
        trim_only = bool(old) and not args.force and set(cuts) != set(old_cuts)             and (args.trim_only or plain(old["sig"]) == plain(sig))
        if not trim_only and not qc_ok(cfg, d, tif, args.qc_ok):
            return 1
        cover = cover_of(meta)
        fill = cfg["districts"].get(d, {}).get("city_fill")
        keep = bool(fill and old and not args.force and set(cuts) == set(old_cuts) and old["sig"][2:4] == sig[2:4])
        if keep:   # a redrawn fill district keeps its merged cover: made again it would shrink to what today's other
            # districts leave, so px far from the redraw (and the sunset, built on these covers) would change
            cover = [tuple(r) for r in old["cover"]]
            sig += [v for v in old["sig"] if str(v).startswith("fill:")]
            print(f"{d}: city_fill cover kept ({len(cover)} rects)")
        elif fill:   # T42: only where no other district has px (+ feather)
            others = [tuple(r) for o, st in ds.items() if o != d for r in st["cover"]]
            cover = fill_cover(cover, others, c["feather_px"])
            print(f"{d}: city_fill cover {sum((r[2] - r[0]) * (r[3] - r[1]) for r in cover) / 1e6:.1f} Mpx")
            sig.append("fill:" + ",".join(sorted(o for o in ds if o != d)))
        if cuts and not keep:
            cover = trim_cover(cover, cuts)
            print(f"{d}: trimmed by {len(cuts)} city.trim_px rects")
        if trim_only:   # only the cut areas (+ the feather / ghost-cut reach of the new cover edges) change
            if args.trim_only:   # keep the old signature apart from the cuts: a changed mosaic still waits for its merge
                sig = [*[v for v in old["sig"] if not (isinstance(v, list) and v[:1] == ["trim"]) and not str(v).startswith("fill:")],
                       *([["trim", [list(t) for t in cuts]]] if cuts else []), *[v for v in old["sig"] if str(v).startswith("fill:")]]
            dirty += [(a - grow, b - grow, cc + grow, e + grow) for a, b, cc, e in {*cuts, *old_cuts}]
            print(f"{d}: trim only ({len({*cuts, *old_cuts})} rects)")
        else:
            if old:
                dirty += [tuple(r) for r in old["cover"]]
            dirty += cover
        city.state["gen"] += 1
        ds[d] = {"tif": str(tif), "sig": sig, "origin": meta["origin_px"], "size": meta["size_px"],
                 "cover": [list(r) for r in cover], "squares": meta.get("squares", []), "gen": city.state["gen"],
                 "rank": names.index(d)}
        print(f"{d}: {meta['size_px'][0]}x{meta['size_px'][1]} px at {meta['origin_px']}, {len(cover)} cover rects, gen {city.state['gen']}")
    if not dirty:
        city.write()
        print("nothing to do")
        return 0
    t0 = time.time()
    print(f"{city.key}: frame {city.W}x{city.H} px, {city.L + 1} levels, {city.T} px tiles")
    city.build(dirty)
    city.write()
    n = sum(1 for _ in city.files.rglob(f"*.{cfg['tiles']['format']}"))
    mb = sum(p.stat().st_size for p in city.files.rglob("*.*")) / 2**20
    print(f"{city.key}: {n} tiles, {mb:.0f} MiB, districts {', '.join(city.order())} ({time.time() - t0:.0f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
