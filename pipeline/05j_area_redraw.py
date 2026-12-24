"""Area redraw (Reddit 2026-12-22, Industriepark Höchst "freestyle"): draw one named area again as ONE batch of AI windows
and paste it into the finished city pyramid, without the district chain (05b -> 05c -> 17 -> 05f/g/i -> 20_city).

Why: the park was drawn by 5 batches (west2, southwest, farwest, fill_w, seam_w): seam / fill strips and window edges
redrawn with half-black inputs (union-crop edges), one try per window (ai_attempts [0]), the generic city prompt
(rows of windows, slate + terracotta roofs, trees) and denoise 1.0 (the AI only "reads" the input via conditioning).
Pipe racks, tanks and columns came out as mush and see-through ghosts. Here: the photo layer (Z4b(d)) is put back
together from the districts' own 05b window inputs (in/<id>_ref.png, so no Google / render data is needed), the area is
drawn as one checkerboard batch with an industrial prompt, a lower denoise (the drawing starts from the real picture,
so tanks / chimneys / halls stay where they are) and several seeds per window (best kept by edge agreement with the
input), recoloured like 05c (AIC2: region colours from the photo layer) and pasted only inside the area's OSM outline
(minus water), feathered; tiles meeting it (+ parents) are written to an overlay cache + a tile folder for a preview
mirror (the real city cache is never written).

  05j_area_redraw.py --area hoechst --step src             photo layer + outline mask + old final crop (frame.json)
  05j_area_redraw.py --area hoechst --step draw --modal    AI windows (Modal ComfyUI tunnel, like 05b --modal)
       --test c3_r2 --denoise 1.0,0.8,0.65 --attempts 0,1  test: these windows alone, every denoise x seed -> test/
  05j_area_redraw.py --area hoechst --step colour          AIC2 recolour (05c) -> aic.png
  05j_area_redraw.py --area hoechst --step paste           paste into the city tiles -> overlay cache + mirror folder
Config: area_redraw (workdir, areas.<name>: osm_relation, sources, margin_px, denoise, attempts, prompt, paste ...).
Idempotent: finished windows / files are skipped unless --force.
"""
from __future__ import annotations

import argparse
import importlib
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pyvips
import requests
from PIL import Image, ImageDraw

from common import box_sum, load_config, m_per_px, view_axes

Image.MAX_IMAGE_PIXELS = None
b5 = importlib.import_module("05b_ai_redraw")
c5 = importlib.import_module("05c_ai_recolour")


def box(m: np.ndarray, r: int) -> np.ndarray:
    return b5.box(m, r)


def area_cfg(cfg: dict[str, Any], name: str) -> tuple[dict[str, Any], Path]:
    ar = cfg["area_redraw"]
    a = ar["areas"][name]
    work = Path(ar["workdir"]) / name
    work.mkdir(parents=True, exist_ok=True)
    return a, work


def gpx(cfg: dict[str, Any], e: float, n: float, z: float = 0.0) -> tuple[float, float]:
    """World EPSG:25832 point -> global image px (common.render_frame's linear map)."""
    right, up, _ = view_axes(cfg)
    m = m_per_px(cfg)
    p = (e - cfg["grid"]["origin_x"], n - cfg["grid"]["origin_y"], z)
    return sum(a * b for a, b in zip(p, right)) / m, -sum(a * b for a, b in zip(p, up)) / m


def osm_rings(cfg: dict[str, Any], a: dict[str, Any], work: Path) -> list[tuple[str, list[tuple[float, float]]]]:
    """Outer / inner rings of the OSM multipolygon in global px (OSM API, cached in the work dir)."""
    from pyproj import Transformer
    f = work / "osm_relation.json"
    if not f.exists():
        r = requests.get(f"https://api.openstreetmap.org/api/0.6/relation/{a['osm_relation']}/full.json",
                         headers={"User-Agent": "tiny-frankfurt-pipeline"}, timeout=60)
        r.raise_for_status()
        f.write_bytes(r.content)
    els = json.loads(f.read_text("utf-8"))["elements"]
    nodes = {e["id"]: e for e in els if e["type"] == "node"}
    ways = {e["id"]: e for e in els if e["type"] == "way"}
    rel = next(e for e in els if e["type"] == "relation" and e["id"] == a["osm_relation"])
    t = Transformer.from_crs(4326, cfg["crs"], always_xy=True)
    # join member ways into closed rings (a ring may be split over several ways)
    segs: dict[str, list[list[int]]] = {"outer": [], "inner": []}
    for m in rel["members"]:
        if m["type"] == "way" and m["ref"] in ways:
            segs["inner" if m["role"] == "inner" else "outer"].append(list(ways[m["ref"]]["nodes"]))
    out = []
    for role, ss in segs.items():
        ss = [s[:] for s in ss]
        while ss:
            ring = ss.pop(0)
            while ring[0] != ring[-1]:
                for i, s in enumerate(ss):
                    if s[0] == ring[-1]:
                        ring += s[1:]
                    elif s[-1] == ring[-1]:
                        ring += s[::-1][1:]
                    else:
                        continue
                    ss.pop(i)
                    break
                else:
                    break   # open ring: close it straight
            pts = [gpx(cfg, *t.transform(nodes[n]["lon"], nodes[n]["lat"])) for n in ring if n in nodes]
            out.append((role, pts))
    return out


# --- step src ------------------------------------------------------------------------------------


def step_src(cfg: dict[str, Any], a: dict[str, Any], work: Path, force: bool) -> int:
    fj = work / "frame.json"
    if fj.exists() and not force:
        print(f"skip src ({fj} exists)")
        return 0
    rings = osm_rings(cfg, a, work)
    allp = [p for _, r in rings for p in r]
    mg = a["margin_px"]
    x0, y0 = math.floor(min(p[0] for p in allp)) - mg, math.floor(min(p[1] for p in allp)) - mg
    x1, y1 = math.ceil(max(p[0] for p in allp)) + mg, math.ceil(max(p[1] for p in allp)) + mg
    w, h = x1 - x0, y1 - y0
    print(f"frame global px ({x0}, {y0}) {w}x{h}, {len(rings)} rings")
    # outline mask (outer minus inner rings)
    mim = Image.new("L", (w, h), 0)
    dr = ImageDraw.Draw(mim)
    for role, pts in sorted(rings, key=lambda r: r[0] != "outer"):
        dr.polygon([(px - x0, py - y0) for px, py in pts], fill=0 if role == "inner" else 255)
    mim.save(work / "outline.png")
    # photo layer from the districts' 05b window inputs (first source wins per px)
    m = cfg["ai_map"]
    n = m["window_px"]
    sx, sy = m["pre_shift_px"]
    src = np.zeros((h, w, 3), np.uint8)
    have = np.zeros((h, w), bool)
    for d in a["sources"]:
        wd = Path(m["workdir"]) / d
        meta = json.loads((wd / "meta.json").read_text("utf-8"))
        ox, oy = meta["origin_px"]
        got = 0
        for wi in meta["windows"]:
            rp = wd / "in" / f"{wi['id']}_ref.png"
            gx, gy = ox + wi["x0"], oy + wi["y0"]   # window's global px; ref[r, c] = photo[gy - sy + r, gx - sx + c]
            px0, py0 = gx - sx, gy - sy
            if px0 >= x1 or py0 >= y1 or px0 + n <= x0 or py0 + n <= y0 or not rp.exists():
                continue
            ref = np.asarray(Image.open(rp).convert("RGB"))
            e = a.get("ref_edge_px", 8)   # crop() edge-pads outside the mosaic: skip a thin rim
            ref, px0, py0 = ref[e:-e, e:-e], px0 + e, py0 + e
            ax0, ay0 = max(px0, x0), max(py0, y0)
            ax1, ay1 = min(px0 + ref.shape[1], x1), min(py0 + ref.shape[0], y1)
            r = ref[ay0 - py0:ay1 - py0, ax0 - px0:ax1 - px0]
            ok = (r.max(-1) > a.get("black_max", 6)) & ~have[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0]
            src[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0][ok] = r[ok]
            have[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0] |= ok
            got += 1
        print(f"  {d}: {got} window inputs, filled {have.mean():.3f}", flush=True)
    Image.fromarray(src).save(work / "src.png")
    Image.fromarray((have * 255).astype(np.uint8)).save(work / "src_have.png")
    # old final (city cache) for the paste + before crops
    old = city_crop(cfg, (x0, y0, x1, y1))
    Image.fromarray(old).save(work / "old.png")
    fj.write_text(json.dumps({"origin": [x0, y0], "size": [w, h], "src_filled": round(float(have.mean()), 4)}), "utf-8")
    return 0


def city_dirs(cfg: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    ar = cfg["area_redraw"]
    cache = Path(ar["city_cache"])
    return cache, json.loads((cache.parent / "state.json").read_text("utf-8"))


def city_crop(cfg: dict[str, Any], b: tuple[int, int, int, int], overlay: Path | None = None) -> np.ndarray:
    cache, st = city_dirs(cfg)
    fx, fy, W, H = st["frame"]
    T = st["tile"]
    L = math.ceil(math.log2(max(W, H)))
    x0, y0, x1, y1 = b
    out = np.zeros((y1 - y0, x1 - x0, 3), np.uint8)
    for ty in range((y0 - fy) // T, (y1 - 1 - fy) // T + 1):
        for tx in range((x0 - fx) // T, (x1 - 1 - fx) // T + 1):
            p = overlay / str(L) / f"{tx}_{ty}.png" if overlay else None
            if not (p and p.exists()):
                p = cache / str(L) / f"{tx}_{ty}.png"
            if not p.exists():
                continue
            t = np.asarray(Image.open(p).convert("RGB"))
            gx, gy = tx * T + fx, ty * T + fy
            ax0, ay0, ax1, ay1 = max(x0, gx), max(y0, gy), min(x1, gx + t.shape[1]), min(y1, gy + t.shape[0])
            out[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0] = t[ay0 - gy:ay1 - gy, ax0 - gx:ax1 - gx]
    return out


# --- step draw -----------------------------------------------------------------------------------


def edge_map(img: np.ndarray, top: float) -> np.ndarray:
    g = img.astype(np.float32).mean(-1)
    gx = np.abs(np.diff(g, axis=1, prepend=g[:, :1]))
    gy = np.abs(np.diff(g, axis=0, prepend=g[:1]))
    mag = gx + gy
    return mag >= np.quantile(mag, 1 - top)


def ink_density(img: np.ndarray, s: dict[str, Any]) -> np.ndarray:
    r = s["ink_r"]
    return box_sum((img.astype(np.int16).max(-1) < s["ink_max"]).astype(np.float32), r, "edge") / (2 * r + 1) ** 2


def score(inp: np.ndarray, out: np.ndarray, regen: np.ndarray, a: dict[str, Any], old: np.ndarray | None = None) -> dict[str, float]:
    """Faithfulness: share of input edges with an output edge within tol px (recall) and the other way (precision),
    on the drawn px; lightness pattern of 16 px blocks (layout / big shapes kept); invented = share of px where the
    output has dense ink lines but the live map (old) had none there (tanks / plants drawn on empty lots), penalised."""
    s = a["score"]
    ei, eo = edge_map(inp, s["edge_top"]), edge_map(out, s["edge_top"])
    t = s["edge_tol_px"]
    ri = box(eo, t) > 0
    ro = box(ei, t) > 0
    rg = regen & (inp.max(-1) > 6)
    nr = max(int((ei & rg).sum()), 1)
    rec = float((ei & ri & rg).sum() / nr)
    prec = float((eo & ro & rg).sum() / max(int((eo & rg).sum()), 1))
    k = s["block_px"]
    hh, ww = (inp.shape[0] // k) * k, (inp.shape[1] // k) * k
    bi = inp[:hh, :ww].astype(np.float32).reshape(hh // k, k, ww // k, k, 3).mean((1, 3))
    bo = out[:hh, :ww].astype(np.float32).reshape(hh // k, k, ww // k, k, 3).mean((1, 3))
    li, lo = bi.mean(-1), bo.mean(-1)   # lightness pattern only (colours come from the photo layer in 05c anyway)
    li, lo = (li - li.mean()) / (li.std() + 1e-6), (lo - lo.mean()) / (lo.std() + 1e-6)
    corr = float((li * lo).mean())
    inv = 0.0
    if old is not None:
        do, dd = ink_density(out, s), ink_density(old, s)
        inv = float((((do - dd) > s["invent_gain"]) & (dd < s["invent_old_max"]) & regen).mean())
    tot = s["w_recall"] * rec + s["w_precision"] * prec + s["w_corr"] * corr - s["w_invent"] * inv
    return {"recall": round(rec, 3), "precision": round(prec, 3), "corr": round(corr, 3), "invent": round(inv, 4),
            "score": round(tot, 4)}


def area_windows(cfg: dict[str, Any], a: dict[str, Any], w: int, h: int, outline: np.ndarray) -> list[dict[str, Any]]:
    wins = b5.windows(cfg, w, h)
    n = cfg["ai_map"]["window_px"]
    near = box(outline > 0, a["window_reach_px"]) > 0
    return [wi for wi in wins if near[wi["y0"]:wi["y0"] + n, wi["x0"]:wi["x0"] + n].any()]


def sample_one(cfg: dict[str, Any], s: Any, work: Path, tag: str, ref: np.ndarray, ctx: np.ndarray, regen: np.ndarray,
               prompt_key: str, seed: int, denoise: float, cache: dict[str, Any]) -> np.ndarray:
    """encode (once per ref + prompt) + sample on the ComfyUI behind cfg comfy.url."""
    cdir = "/tmp/cond" if cfg.get("_modal") else str(work / "cond")
    rp = b5.save_png(ref, work / "in" / f"{tag}_ref.png")
    pt = f"{cdir}/{tag}_{prompt_key}.pt"
    if pt not in cache:
        s.run(lambda: b5.encode_graph(cfg, b5.up(cfg, rp), Path(pt) if not cfg.get("_modal") else pt, prompt_key))
        cache[pt] = True
    cp = b5.save_png(ctx, work / "in" / f"{tag}_canvas.png")
    mp = b5.save_png((regen * 255).astype(np.uint8), work / "in" / f"{tag}_mask.png")
    hist = s.run(lambda: b5.sample_graph(cfg, pt, b5.up(cfg, cp), b5.up(cfg, mp), seed, denoise))
    for k in range(4):   # the Modal tunnel sometimes drops a download (read timeout): fetch again
        try:
            return b5.fetch(cfg, hist)
        except requests.RequestException as e:
            print(f"  fetch failed ({e.__class__.__name__}), retry {k + 1}", flush=True)
            time.sleep(5)
    return b5.fetch(cfg, hist)


def step_draw(cfg: dict[str, Any], a: dict[str, Any], work: Path, args: Any) -> int:
    m = cfg["ai_map"]
    n, blend = m["window_px"], m["blend_px"]
    sx, sy = m["pre_shift_px"]
    src = np.asarray(Image.open(work / "src.png").convert("RGB"))
    oldp = np.asarray(Image.open(work / "old.png").convert("RGB"))
    outline = np.asarray(Image.open(work / "outline.png"))
    h, w = src.shape[:2]
    wins = area_windows(cfg, a, w, h, outline)
    for sub in ("in", "cond", "raw", "tiles", "test"):
        (work / sub).mkdir(exist_ok=True)
    meta_p = work / "draw.json"
    meta = json.loads(meta_p.read_text("utf-8")) if meta_p.exists() and not args.force else {"tiles": {}}
    prompt_key = a["prompt"]
    dens = [float(v) for v in args.denoise.split(",")] if args.denoise else [a["denoise"]]
    atts = [int(v) for v in args.attempts.split(",")] if args.attempts else a["attempts"]
    s = b5.Session(cfg, work / "comfy.log")
    cache: dict[str, Any] = {}
    jobs: list[float] = []
    t0 = time.time()
    if args.test:   # windows alone (no context), every denoise x seed: pick the recipe by eye
        for wid in args.test.split(","):
            wi = next(q for q in wins if q["id"] == wid)
            x0, y0 = wi["x0"], wi["y0"]
            inp = src[y0:y0 + n, x0:x0 + n]
            ref = b5.crop(src, x0 - sx, y0 - sy, n)
            regen = np.ones((n, n), bool)
            for pk in (args.prompts.split(",") if args.prompts else [prompt_key]):
                for dn in dens:
                    for so in atts:
                        f = work / "test" / f"{wid}_{pk}_d{int(dn * 100)}_s{so}.png"
                        if f.exists() and not args.force:
                            continue
                        t = time.time()
                        out = sample_one(cfg, s, work, f"test_{wid}", ref, inp, regen, pk, cfg["seed"] + wi["index"] * 100 + so, dn, cache)
                        jobs.append(round(time.time() - t, 1))
                        Image.fromarray(out).save(f)
                        print(f"test {f.name}: {jobs[-1]} s {score(inp, out, regen, a)}", flush=True)
        print(f"{len(jobs)} jobs, {time.time() - t0:.0f} s")
        return 0
    # whole area: checkerboard rounds (05b), several seeds per window, best score kept
    canvas = src.copy()
    known = np.zeros((h, w), bool)
    dn = dens[0]
    print(f"{len(wins)} windows, denoise {dn}, seeds {atts}, prompt {prompt_key}", flush=True)
    for wi in wins:
        tid, x0, y0 = wi["id"], wi["x0"], wi["y0"]
        tp = work / "tiles" / f"{tid}.png"
        inp = src[y0:y0 + n, x0:x0 + n]
        k = known[y0:y0 + n, x0:x0 + n]
        regen = ~(box(k, blend) >= 0.999) if k.any() else np.ones((n, n), bool)
        if not tp.exists():
            ctx = np.where(k[..., None], canvas[y0:y0 + n, x0:x0 + n], inp)
            ref = b5.crop(src, x0 - sx, y0 - sy, n)
            tries, best = [], None
            for so in atts:
                seed = cfg["seed"] + wi["index"] * 100 + so
                t = time.time()
                out = sample_one(cfg, s, work, tid, ref, ctx, regen, prompt_key, seed, dn, cache)
                jobs.append(round(time.time() - t, 1))
                Image.fromarray(out).save(work / "raw" / f"{tid}_s{so}.png")
                sc = score(inp, out, regen, a, oldp[y0:y0 + n, x0:x0 + n])
                tries.append({"seed": seed, "denoise": dn, "seconds": jobs[-1], **sc})
                print(f"{tid} r{wi['round']} s{so}: {jobs[-1]} s {sc}", flush=True)
                if best is None or sc["score"] > best[1]["score"]:
                    best = (out, sc, so)
            Image.fromarray(best[0]).save(tp)
            meta["tiles"][tid] = {"x0": x0, "y0": y0, "round": wi["round"], "chosen": best[2], "tries": tries}
            meta_p.write_text(json.dumps(meta, indent=1), "utf-8")
        pick = (a.get("choose") or {}).get(tid)   # hand pick after a look (best score drew tanks on an empty lot)
        tile = work / "raw" / f"{tid}_s{pick}.png" if pick is not None else tp
        b5.paste(canvas, known, wi, np.asarray(Image.open(tile).convert("RGB")), regen, blend)
    s.close()
    meta["windows"] = wins
    meta["jobs"] = len(jobs)
    meta["sample_seconds"] = round(time.time() - t0, 1)
    meta_p.write_text(json.dumps(meta, indent=1), "utf-8")
    drawn = np.zeros((h, w), bool)
    for wi in wins:
        drawn[wi["y0"]:wi["y0"] + n, wi["x0"]:wi["x0"] + n] = True
    Image.fromarray(np.where(drawn[..., None], canvas, 0).astype(np.uint8)).save(work / "ai.png")
    Image.fromarray((drawn * 255).astype(np.uint8)).save(work / "ai_drawn.png")
    print(f"ai.png: {len(jobs)} jobs, {time.time() - t0:.0f} s")
    return 0


# --- step colour ---------------------------------------------------------------------------------


def recolour(cfg: dict[str, Any], src: np.ndarray, ai: np.ndarray, variant: str) -> np.ndarray:
    base, la, big = c5.recolour(src, ai, cfg)
    return c5.to_rgb(c5.variant(base, la, big, cfg["ai_recolour"]["variants"][variant]))


def step_colour(cfg: dict[str, Any], a: dict[str, Any], work: Path, force: bool) -> int:
    f = work / "aic.png"
    if f.exists() and not force:
        print(f"skip colour ({f} exists)")
        return 0
    src = np.asarray(Image.open(work / "src.png").convert("RGB"))
    ai = np.asarray(Image.open(work / "ai.png").convert("RGB"))
    out = recolour(cfg, src, ai, a["variant"])
    Image.fromarray(out).save(f)
    print(f"{f}: {out.shape[1]}x{out.shape[0]}")
    return 0


# --- step paste ----------------------------------------------------------------------------------


def paste_alpha(cfg: dict[str, Any], a: dict[str, Any], work: Path) -> np.ndarray:
    """Where the new picture shows: the OSM outline (grown by grow_px), minus water (old final keeps its one river
    colour) and minus px the AI did not draw, feathered over feather_px."""
    p = a["paste"]
    outline = np.asarray(Image.open(work / "outline.png")) > 0
    drawn = np.asarray(Image.open(work / "ai_drawn.png")) > 0
    old = np.asarray(Image.open(work / "old.png").convert("RGB"))
    src = np.asarray(Image.open(work / "src.png").convert("RGB"))
    m = box(outline, p["grow_px"]) > 0 if p["grow_px"] else outline
    wrgb = np.array(cfg["ai_map"]["water_final"]["src_rgb"], np.int16)
    water = (np.abs(src.astype(np.int16) - wrgb).sum(-1) <= p["water_tol"]) | \
            (np.abs(old.astype(np.int16) - np.array(p["old_water_rgb"], np.int16)).sum(-1) <= p["water_tol"])
    # only big water (the river): dark slate roofs + shadows have the same colour as Z4b water, so keep px whose
    # (2 r + 1)^2 box is nearly all water, then grow back by r (the bank)
    r = p["water_core_r"]
    core = box(water, r) >= p["water_core_share"]
    lab = np.ndarray(core.shape, np.int32, pyvips.Image.new_from_array(core.astype(np.uint8)).labelregions().write_to_memory())
    big = np.bincount(lab.ravel()) >= p["water_min_px"]   # river parts only, not one big dark roof
    big[np.bincount(lab.ravel(), weights=core.ravel()) == 0] = False
    water = box(big[lab] & core, r + 2) > 0
    m &= ~(box(water, p["water_grow_px"]) > 0) if p["water_grow_px"] else ~water
    m &= ~(box(~drawn, p["feather_px"] + 8) > 0)
    f = p["feather_px"]
    al = box(m.astype(np.float32), f)
    return np.where(m, al, 0.0) if p.get("inside_only") else al


def step_paste(cfg: dict[str, Any], a: dict[str, Any], work: Path, force: bool) -> int:
    city_mod = importlib.import_module("20_city")
    fr = json.loads((work / "frame.json").read_text("utf-8"))
    x0, y0 = fr["origin"]
    w, h = fr["size"]
    new = np.asarray(Image.open(work / "aic.png").convert("RGB")).astype(np.float32)
    old = np.asarray(Image.open(work / "old.png").convert("RGB")).astype(np.float32)
    al = paste_alpha(cfg, a, work)
    comp = np.clip(old * (1 - al[..., None]) + new * al[..., None] + 0.5, 0, 255).astype(np.uint8)
    Image.fromarray(comp).save(work / "after.png")
    Image.fromarray((al * 255).astype(np.uint8)).save(work / "paste_alpha.png")
    cache, st = city_dirs(cfg)
    ar = cfg["area_redraw"]
    ov = Path(ar["overlay_dir"]) / "cache"
    mirror_files = Path(ar["overlay_dir"]) / "mirror" / a["mirror_folder"] / f"{cfg['city']['name']}_{cfg['city']['style']}_files"

    class Overlay(city_mod.City):
        def cpath(self, l: int, x: int, y: int) -> Path:
            return ov / str(l) / f"{x}_{y}.png"

        def wpath(self, l: int, x: int, y: int) -> Path:
            return mirror_files / str(l) / f"{x}_{y}.{self.cfg['tiles']['format']}"

        def load(self, l: int, x: int, y: int) -> np.ndarray | None:
            p = self.cpath(l, x, y)
            if not p.exists():
                p = cache / str(l) / f"{x}_{y}.png"
                if not p.exists():
                    return None
            im = Image.open(p)
            arr = np.asarray(im.convert("RGBA"))
            return arr

    c = Overlay(cfg, cfg["city"]["name"], cfg["city"]["style"])
    c.state = st
    c.fx, c.fy, c.W, c.H = st["frame"]
    c.L = math.ceil(math.log2(max(c.W, c.H)))
    T = c.T
    ys, xs = np.nonzero(al > 0)
    bx0, by0, bx1, by1 = x0 + xs.min(), y0 + ys.min(), x0 + xs.max() + 1, y0 + ys.max() + 1
    todo = c.tiles_meeting([(bx0, by0, bx1, by1)])
    t0 = time.time()
    n = 0
    for tx, ty in sorted(todo):
        gx, gy = tx * T + c.fx, ty * T + c.fy
        cur = c.load(c.L, tx, ty)
        if cur is None:
            continue
        cur = cur.copy()
        ax0, ay0 = max(gx, x0), max(gy, y0)
        ax1, ay1 = min(gx + cur.shape[1], x0 + w), min(gy + cur.shape[0], y0 + h)
        if ax1 <= ax0 or ay1 <= ay0:
            continue
        a_ = al[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0]
        if not (a_ > 0).any():
            continue
        on = cur[ay0 - gy:ay1 - gy, ax0 - gx:ax1 - gx, 3] > 0   # never paint outside the map cover
        sub = comp[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0]
        cur[ay0 - gy:ay1 - gy, ax0 - gx:ax1 - gx, :3] = np.where(on[..., None], sub, cur[ay0 - gy:ay1 - gy, ax0 - gx:ax1 - gx, :3])
        n += c.save(c.L, tx, ty, cur)
    print(f"level {c.L}: {n} tiles ({time.time() - t0:.1f} s)", flush=True)
    todo = {(x // 2, y // 2) for x, y in todo}
    for l in range(c.L - 1, -1, -1):
        k = sum(c.make_parent(l, x, y) for x, y in sorted(todo))
        print(f"level {l}: {k} tiles", flush=True)
        todo = {(x // 2, y // 2) for x, y in todo}
    print(f"overlay cache {ov}, mirror tiles {mirror_files} ({time.time() - t0:.0f} s)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--force", action="store_true", help="redo finished work")
    ap.add_argument("--area", required=True, help="key of config area_redraw.areas")
    ap.add_argument("--step", required=True, choices=["src", "draw", "colour", "paste"])
    ap.add_argument("--modal", action="store_true", help="draw: ComfyUI on a Modal cloud GPU (tunnel, like 05b --modal)")
    ap.add_argument("--test", default="", help="draw: only these window ids, alone, every --denoise x --attempts -> test/")
    ap.add_argument("--denoise", default="", help="draw: comma list (test) or one value (whole area); default config")
    ap.add_argument("--attempts", default="", help="draw: comma list of seed offsets; default config")
    ap.add_argument("--prompts", default="", help="draw --test: comma list of ai_redraw prompt keys")
    args = ap.parse_args()
    cfg = load_config()
    a, work = area_cfg(cfg, args.area)
    if args.step == "src":
        return step_src(cfg, a, work, args.force)
    if args.step == "colour":
        return step_colour(cfg, a, work, args.force)
    if args.step == "paste":
        return step_paste(cfg, a, work, args.force)
    if not args.modal:
        return step_draw(cfg, a, work, args)
    import modal
    os.environ["TF_MODAL_SERVE_TIMEOUT_S"] = str(a["modal_serve_timeout_s"])
    from modal_redraw import app, serve
    t0 = time.time()
    with modal.enable_output(), app.run(), modal.Dict.ephemeral() as state:
        call = serve.spawn(state)
        while "url" not in state:
            if time.time() - t0 > 900:
                raise TimeoutError("Modal ComfyUI did not start")
            time.sleep(2)
        cfg["comfy"]["url"], cfg["_modal"] = state["url"], True
        print(f"Modal ComfyUI at {state['url']} after {time.time() - t0:.0f} s", flush=True)
        try:
            return step_draw(cfg, a, work, args)
        finally:
            state["stop"] = True
            try:
                call.get(timeout=120)
            except Exception as e:  # noqa: BLE001  (make sure the GPU stops)
                print("serve end:", e)
                call.cancel()
            print(f"Modal wall time {time.time() - t0:.0f} s")


if __name__ == "__main__":
    sys.exit(main())
